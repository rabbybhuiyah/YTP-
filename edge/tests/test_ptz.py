import base64
import hashlib
import re

import httpx

from agent.ptz import Onvif, probe

PASSWORD = "S3cret-pw"

TIME = """<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:tt="http://www.onvif.org/ver10/schema"><s:Body>
<tds:GetSystemDateAndTimeResponse xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><tds:SystemDateAndTime>
<tt:UTCDateTime><tt:Time><tt:Hour>3</tt:Hour><tt:Minute>25</tt:Minute><tt:Second>19</tt:Second></tt:Time>
<tt:Date><tt:Year>2026</tt:Year><tt:Month>11</tt:Month><tt:Day>13</tt:Day></tt:Date></tt:UTCDateTime>
</tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse></s:Body></s:Envelope>"""
INFO = """<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body><tds:GetDeviceInformationResponse xmlns:tds="http://www.onvif.org/ver10/device/wsdl">
<tds:Manufacturer>IMOU</tds:Manufacturer><tds:Model>IPC-A22EP</tds:Model><tds:FirmwareVersion>2.8.0</tds:FirmwareVersion>
</tds:GetDeviceInformationResponse></s:Body></s:Envelope>"""
CAPS = """<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:tt="http://www.onvif.org/ver10/schema"><s:Body>
<tds:GetCapabilitiesResponse xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><tds:Capabilities>
<tt:Media><tt:XAddr>http://10.9.9.9:80/onvif/media_service</tt:XAddr></tt:Media>
<tt:PTZ><tt:XAddr>http://10.9.9.9:80/onvif/ptz_service</tt:XAddr></tt:PTZ>
</tds:Capabilities></tds:GetCapabilitiesResponse></s:Body></s:Envelope>"""
PROFILES = """<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body><trt:GetProfilesResponse xmlns:trt="http://www.onvif.org/ver10/media/wsdl">
<trt:Profiles token="MediaProfile000"/><trt:Profiles token="MediaProfile001"/></trt:GetProfilesResponse></s:Body></s:Envelope>"""
PRESETS = """<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:tt="http://www.onvif.org/ver10/schema"><s:Body>
<tptz:GetPresetsResponse xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl">
<tptz:Preset token="1"><tt:Name>Door</tt:Name></tptz:Preset><tptz:Preset token="2"><tt:Name>Till</tt:Name></tptz:Preset>
</tptz:GetPresetsResponse></s:Body></s:Envelope>"""
FAULT = """<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body><s:Fault><s:Code><s:Value>s:Sender</s:Value></s:Code>
<s:Reason><s:Text>Sender not Authorized</s:Text></s:Reason></s:Fault></s:Body></s:Envelope>"""


def digest_ok(body: str) -> bool:
    m = {k: re.search(f"<wsse:{k}[^>]*>([^<]+)<", body) for k in ("Password", "Nonce")}
    created = re.search(r"<wsu:Created>([^<]+)<", body)
    if not all(m.values()) or not created:
        return False
    expect = hashlib.sha1(base64.b64decode(m["Nonce"].group(1)) + created.group(1).encode() + PASSWORD.encode()).digest()
    return base64.b64decode(m["Password"].group(1)) == expect and created.group(1).startswith("2026-11-13T03:2")


def onvif_camera(request: httpx.Request) -> httpx.Response:
    body = request.content.decode()
    if request.url.path.startswith("/cgi-bin/"):
        return httpx.Response(404)
    if "GetSystemDateAndTime" in body:
        return httpx.Response(200, text=TIME)
    if not digest_ok(body):
        return httpx.Response(400, text=FAULT)
    assert request.url.host == "cam"  # advertised 10.9.9.9 is rewritten to the address we used
    for op, reply in (("GetDeviceInformation", INFO), ("GetCapabilities", CAPS),
                      ("GetProfiles", PROFILES), ("GetPresets", PRESETS)):
        if op in body:
            return httpx.Response(200, text=reply)
    raise AssertionError(f"probe sent an unexpected request: {body[:200]}")  # e.g. a move


def test_probe_finds_onvif_ptz_and_never_moves_or_leaks():
    client = httpx.Client(transport=httpx.MockTransport(onvif_camera))
    out = probe("cam", "admin", PASSWORD, client=client)
    text = "\n".join(out)
    assert "ONVIF login: OK, IMOU IPC-A22EP" in text
    assert "ONVIF pan/tilt: YES, 2 preset(s): Door, Till" in text
    assert out[-1] == "RESULT: pan/tilt can be controlled locally"
    assert PASSWORD not in text


def test_probe_reports_wrong_password():
    client = httpx.Client(transport=httpx.MockTransport(onvif_camera))
    out = probe("cam", "admin", "wrong", client=client)
    assert any("Sender not Authorized" in line for line in out)
    assert out[-1] == "RESULT: no local pan/tilt control found"


def test_probe_uses_dahua_web_api_when_there_is_no_onvif():
    def camera(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/onvif"):
            return httpx.Response(404, text="not found")
        if "Authorization" not in request.headers:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Digest realm="Login to cam", nonce="abc", qop="auth"'})
        if "magicBox" in str(request.url):
            return httpx.Response(200, text="type=IPC-A22EP\r\n")
        if "getPresets" in str(request.url):
            return httpx.Response(200, text="presets[0].Index=1\r\npresets[0].Name=Door\r\n")
        raise AssertionError(f"unexpected {request.url}")

    out = probe("cam", "admin", PASSWORD, client=httpx.Client(transport=httpx.MockTransport(camera)))
    assert "ONVIF: not available (HTTP 404, not an ONVIF reply)" in out
    assert "Dahua web API: OK, device type type=IPC-A22EP" in out
    assert "Dahua pan/tilt: YES, 1 preset(s): Door" in out
    assert out[-1] == "RESULT: pan/tilt can be controlled locally"


def test_probe_with_nothing_available():
    out = probe("cam", "admin", PASSWORD, client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404))))
    assert out[-1] == "RESULT: no local pan/tilt control found"


def test_onvif_move_and_stop_messages():
    sent = []

    def camera(request):
        body = request.content.decode()
        sent.append(body)
        return httpx.Response(200, text=TIME if "GetSystemDateAndTime" in body else "<s:Envelope xmlns:s='http://www.w3.org/2003/05/soap-envelope'><s:Body/></s:Envelope>")

    o = Onvif("cam", "admin", PASSWORD, client=httpx.Client(transport=httpx.MockTransport(camera)))
    o.ptz_url, o.profile = "http://cam/onvif/ptz_service", "MediaProfile000"
    o.move(0, -0.5)
    o.stop()
    o.goto_preset("2")
    assert '<tt:PanTilt x="0.00" y="-0.50"/>' in sent[0]
    assert "<tptz:Stop>" in sent[1] and "<tptz:PresetToken>2</tptz:PresetToken>" in sent[2]
