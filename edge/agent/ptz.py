"""Pan/tilt control for network cameras, over ONVIF or the Dahua/IMOU web API.

Also a read-only check that tells which one a camera supports:

    python -m agent.ptz probe 192.168.0.109

It asks for the camera's password (never printed) and does not move the camera.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "tds": "http://www.onvif.org/ver10/device/wsdl",
    "trt": "http://www.onvif.org/ver10/media/wsdl",
    "tptz": "http://www.onvif.org/ver20/ptz/wsdl",
    "tt": "http://www.onvif.org/ver10/schema",
}


class PtzError(Exception):
    pass


@dataclass
class Preset:
    token: str
    name: str


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find_all(root: ET.Element, name: str) -> list[ET.Element]:
    return [e for e in root.iter() if _local(e.tag) == name]


def _find_text(root: ET.Element, name: str) -> str | None:
    for e in root.iter():
        if _local(e.tag) == name and e.text:
            return e.text.strip()
    return None


class Onvif:
    """Just enough ONVIF for presets and moves. Uses WS-UsernameToken digest auth."""

    def __init__(self, host: str, user: str, password: str, port: int = 80,
                 client: httpx.Client | None = None, timeout: float = 6.0):
        self.base = f"http://{host}:{port}"
        self.user, self.password = user, password
        self.client = client or httpx.Client(timeout=timeout)
        self.clock_offset = timedelta(0)  # camera time minus our time; the digest must use camera time
        self.ptz_url: str | None = None
        self.media_url: str | None = None
        self.profile: str | None = None

    def _security(self) -> str:
        nonce = os.urandom(16)
        created = (datetime.now(timezone.utc) + self.clock_offset).strftime("%Y-%m-%dT%H:%M:%SZ")
        digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + self.password.encode()).digest()).decode()
        return (
            '<wsse:Security s:mustUnderstand="1" '
            'xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd" '
            'xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
            f"<wsse:UsernameToken><wsse:Username>{_xml(self.user)}</wsse:Username>"
            '<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/'
            f'oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</wsse:Password>'
            '<wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/'
            f'oasis-200401-wss-soap-message-security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}</wsse:Nonce>'
            f"<wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security>"
        )

    def call(self, url: str, body: str, auth: bool = True) -> ET.Element:
        header = f"<s:Header>{self._security()}</s:Header>" if auth else ""
        envelope = (
            f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{NS["s"]}" '
            f'xmlns:tds="{NS["tds"]}" xmlns:trt="{NS["trt"]}" xmlns:tptz="{NS["tptz"]}" xmlns:tt="{NS["tt"]}">'
            f"{header}<s:Body>{body}</s:Body></s:Envelope>"
        )
        r = self.client.post(url, content=envelope.encode(),
                             headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError:
            raise PtzError(f"HTTP {r.status_code}, not an ONVIF reply")
        fault = _find_text(root, "Text") if _find_all(root, "Fault") else None
        if r.status_code >= 400 or fault:
            raise PtzError(fault or f"HTTP {r.status_code}")
        return root

    def sync_clock(self) -> datetime:
        root = self.call(f"{self.base}/onvif/device_service", "<tds:GetSystemDateAndTime/>", auth=False)
        utc = next((e for e in root.iter() if _local(e.tag) == "UTCDateTime"), None)
        if utc is None:
            raise PtzError("camera did not report its time")
        v = {(_local(e.tag)): int(e.text) for e in utc.iter() if e.text and e.text.strip().isdigit()}
        cam = datetime(v["Year"], v["Month"], v["Day"], v["Hour"], v["Minute"], v["Second"], tzinfo=timezone.utc)
        self.clock_offset = cam - datetime.now(timezone.utc)
        return cam

    def device_info(self) -> dict:
        root = self.call(f"{self.base}/onvif/device_service", "<tds:GetDeviceInformation/>")
        return {k: _find_text(root, k) for k in ("Manufacturer", "Model", "FirmwareVersion")}

    def connect(self) -> None:
        """Finds the media and PTZ services and the first video profile."""
        self.sync_clock()
        root = self.call(f"{self.base}/onvif/device_service",
                         "<tds:GetCapabilities><tds:Category>All</tds:Category></tds:GetCapabilities>")
        for section in ("Media", "PTZ"):
            el = next((e for e in root.iter() if _local(e.tag) == section), None)
            addr = _find_text(el, "XAddr") if el is not None else None
            if addr:
                setattr(self, "media_url" if section == "Media" else "ptz_url", self._local_url(addr))
        if not self.media_url:
            raise PtzError("no media service")
        profiles = _find_all(self.call(self.media_url, "<trt:GetProfiles/>"), "Profiles")
        if not profiles:
            raise PtzError("no video profiles")
        self.profile = profiles[0].get("token")

    def _local_url(self, addr: str) -> str:
        # Cameras sometimes advertise an address we cannot reach (another IP or port); keep the path.
        path = re.sub(r"^https?://[^/]+", "", addr)
        return f"{self.base}{path}"

    def _ptz(self, body: str) -> ET.Element:
        if not self.ptz_url or not self.profile:
            raise PtzError("this camera offers no ONVIF PTZ service")
        return self.call(self.ptz_url, body)

    def presets(self) -> list[Preset]:
        root = self._ptz(f"<tptz:GetPresets><tptz:ProfileToken>{_xml(self.profile)}</tptz:ProfileToken></tptz:GetPresets>")
        return [Preset(token=p.get("token") or "", name=_find_text(p, "Name") or p.get("token") or "")
                for p in _find_all(root, "Preset")]

    def goto_preset(self, token: str) -> None:
        self._ptz(f"<tptz:GotoPreset><tptz:ProfileToken>{_xml(self.profile)}</tptz:ProfileToken>"
                  f"<tptz:PresetToken>{_xml(token)}</tptz:PresetToken></tptz:GotoPreset>")

    def set_preset(self, name: str) -> str:
        root = self._ptz(f"<tptz:SetPreset><tptz:ProfileToken>{_xml(self.profile)}</tptz:ProfileToken>"
                         f"<tptz:PresetName>{_xml(name)}</tptz:PresetName></tptz:SetPreset>")
        return _find_text(root, "PresetToken") or ""

    def move(self, pan: float, tilt: float) -> None:
        """Starts moving at the given speeds (-1..1); call stop() to end."""
        self._ptz(f"<tptz:ContinuousMove><tptz:ProfileToken>{_xml(self.profile)}</tptz:ProfileToken>"
                  f'<tptz:Velocity><tt:PanTilt x="{pan:.2f}" y="{tilt:.2f}"/></tptz:Velocity></tptz:ContinuousMove>')

    def stop(self) -> None:
        self._ptz(f"<tptz:Stop><tptz:ProfileToken>{_xml(self.profile)}</tptz:ProfileToken>"
                  "<tptz:PanTilt>true</tptz:PanTilt><tptz:Zoom>true</tptz:Zoom></tptz:Stop>")


class DahuaHttp:
    """The Dahua/IMOU CGI interface (HTTP digest auth)."""

    def __init__(self, host: str, user: str, password: str, port: int = 80,
                 client: httpx.Client | None = None, timeout: float = 6.0):
        self.base = f"http://{host}:{port}"
        self.client = client or httpx.Client(timeout=timeout)
        self.auth = httpx.DigestAuth(user, password)

    def get(self, path: str) -> httpx.Response:
        return self.client.get(f"{self.base}{path}", auth=self.auth)

    def device_type(self) -> str:
        r = self.get("/cgi-bin/magicBox.cgi?action=getDeviceType")
        if r.status_code != 200:
            raise PtzError(f"HTTP {r.status_code}")
        return r.text.strip()

    def presets(self) -> list[Preset]:
        r = self.get("/cgi-bin/ptz.cgi?action=getPresets&channel=1")
        if r.status_code != 200:
            raise PtzError(f"HTTP {r.status_code}")
        found: dict[str, dict[str, str]] = {}
        for m in re.finditer(r"presets\[(\d+)\]\.(\w+)=(.*)", r.text):
            found.setdefault(m.group(1), {})[m.group(2)] = m.group(3).strip()
        return [Preset(token=v.get("Index", k), name=v.get("Name", v.get("Index", k))) for k, v in found.items()]

    def goto_preset(self, token: str) -> None:
        r = self.get(f"/cgi-bin/ptz.cgi?action=start&channel=1&code=GotoPreset&arg1=0&arg2={int(token)}&arg3=0")
        if r.status_code != 200:
            raise PtzError(f"HTTP {r.status_code}")

    _moving: str | None = None

    def move(self, pan: float, tilt: float) -> None:
        """Starts moving; pan/tilt in -1..1 (right and up are positive). Speeds map to Dahua's 1..8."""
        horizontal = "Right" if pan > 0.05 else "Left" if pan < -0.05 else ""
        vertical = "Up" if tilt > 0.05 else "Down" if tilt < -0.05 else ""
        if not horizontal and not vertical:
            self.stop()
            return
        code = f"{horizontal}{vertical}" if horizontal and vertical else horizontal or vertical
        hs = max(1, min(8, round(abs(pan) * 8)))
        vs = max(1, min(8, round(abs(tilt) * 8)))
        if code in ("Left", "Right"):
            args = f"arg1=0&arg2={hs}&arg3=0"
        elif code in ("Up", "Down"):
            args = f"arg1=0&arg2={vs}&arg3=0"
        else:  # diagonal: vertical speed, then horizontal speed
            args = f"arg1={vs}&arg2={hs}&arg3=0"
        if self._moving and self._moving != code:
            self.stop()
        r = self.get(f"/cgi-bin/ptz.cgi?action=start&channel=1&code={code}&{args}")
        if r.status_code != 200:
            raise PtzError(f"HTTP {r.status_code}")
        self._moving = code

    def stop(self) -> None:
        if not self._moving:
            return
        r = self.get(f"/cgi-bin/ptz.cgi?action=stop&channel=1&code={self._moving}&arg1=0&arg2=0&arg3=0")
        self._moving = None
        if r.status_code != 200:
            raise PtzError(f"HTTP {r.status_code}")


def _xml(text: str | None) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def probe(host: str, user: str, password: str, port: int = 80, client: httpx.Client | None = None,
          check_speaker: bool = False) -> list[str]:
    """Read-only: reports what the camera supports. Never moves it, never returns the password."""
    out: list[str] = []
    onvif = Onvif(host, user, password, port, client)
    try:
        cam_time = onvif.sync_clock()
        out.append(f"ONVIF: answers (camera clock {cam_time:%Y-%m-%d %H:%M} UTC)")
        try:
            info = onvif.device_info()
            out.append(f"ONVIF login: OK, {info.get('Manufacturer')} {info.get('Model')} firmware {info.get('FirmwareVersion')}")
            onvif.connect()
            out.append(f"ONVIF video profile: {onvif.profile}")
            if onvif.ptz_url:
                presets = onvif.presets()
                out.append(f"ONVIF pan/tilt: YES, {len(presets)} preset(s): "
                           + (", ".join(p.name for p in presets[:10]) or "none saved yet"))
            else:
                out.append("ONVIF pan/tilt: no PTZ service")
        except PtzError as exc:
            out.append(f"ONVIF login or pan/tilt: failed ({exc})")
    except (PtzError, httpx.HTTPError) as exc:
        out.append(f"ONVIF: not available ({exc})")

    dahua = DahuaHttp(host, user, password, port, client)
    try:
        out.append(f"Dahua web API: OK, device type {dahua.device_type()}")
        try:
            presets = dahua.presets()
            out.append(f"Dahua pan/tilt: YES, {len(presets)} preset(s): "
                       + (", ".join(p.name for p in presets[:10]) or "none saved yet"))
        except PtzError as exc:
            out.append(f"Dahua pan/tilt: not available ({exc})")
    except (PtzError, httpx.HTTPError) as exc:
        out.append(f"Dahua web API: not available ({exc})")

    ok = any(line.startswith(("ONVIF pan/tilt: YES", "Dahua pan/tilt: YES")) for line in out)
    out.append("RESULT: pan/tilt can be controlled locally" if ok
               else "RESULT: no local pan/tilt control found")
    if check_speaker:
        out.extend(probe_speaker(host, user, password, port))
    return out


def probe_speaker(host: str, user: str, password: str, port: int = 80) -> list[str]:
    """Checks the camera accepts sound, by sending a quarter second of silence (nothing audible)."""
    from .speaker import CameraLogin, DahuaSpeaker, SpeakerError

    try:
        DahuaSpeaker(CameraLogin(host, port, user, password)).play(b"\xd5" * 2000)  # A-law silence
        return ["Speaker: YES, the camera accepted sound", "RESULT: talking and playing sounds should work"]
    except SpeakerError as exc:
        return [f"Speaker: not available ({exc})", "RESULT: the speaker cannot be used this way"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Check a camera's pan/tilt and speaker support (does not move it)")
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("probe")
    pr.add_argument("host")
    pr.add_argument("--user", default="admin")
    pr.add_argument("--port", type=int, default=80)
    args = p.parse_args(argv)
    password = getpass.getpass("Camera password (not shown): ")
    for line in probe(args.host, args.user, password, args.port, check_speaker=True):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
