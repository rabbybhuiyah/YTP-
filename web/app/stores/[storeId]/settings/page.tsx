"use client";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Shell } from "@/components/Shell";
import { api, type Camera, type Device, type Me, type Store } from "@/lib/api";
import { ago } from "@/lib/format";
import { useApi } from "@/lib/useApi";

const ONLINE_MS = 5 * 60_000;

export default function Settings() {
  const { storeId } = useParams<{ storeId: string }>();
  const router = useRouter();
  const me = useApi<Me>("/auth/me");
  const store = useApi<Store>(`/stores/${storeId}`);
  const cameras = useApi<Camera[]>(`/stores/${storeId}/cameras`);
  const devices = useApi<Device[]>(`/stores/${storeId}/devices`, 30_000);
  // null until the user edits; until then the form shows the saved values
  const [edited, setEdited] = useState<{ name: string; timezone: string } | null>(null);
  const form = edited ?? { name: store.data?.name ?? "", timezone: store.data?.timezone ?? "" };
  const setForm = setEdited;
  const [now, setNow] = useState(() => Date.now());
  const [cam, setCam] = useState({ name: "", rtsp_url: "" });
  const [deviceName, setDeviceName] = useState("");
  const [created, setCreated] = useState<Device | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const canEdit = me.data?.role !== "viewer";

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(id);
  }, []);

  const run = async (fn: () => Promise<unknown>) => {
    try { setError(null); await fn(); } catch (e) { setError((e as Error).message); }
  };
  const isOnline = (d: Device) => !!d.last_seen_at && now - new Date(d.last_seen_at).getTime() < ONLINE_MS;

  return (
    <Shell>
      <div className="head"><h1>Store settings</h1></div>
      {error && <p className="err" style={{ marginBottom: 12 }}>{error}</p>}
      <div className="grid two">
        <form className="card" onSubmit={(e) => { e.preventDefault(); run(async () => {
          await api(`/stores/${storeId}`, { method: "PATCH", body: form }); store.reload(); setSaved(true); setTimeout(() => setSaved(false), 2000);
        }); }}>
          <h2 style={{ marginBottom: 12 }}>Store</h2>
          <div className="field">
            <label htmlFor="sname">Name</label>
            <input id="sname" required disabled={!canEdit} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="stz">Timezone (IANA name, e.g. Asia/Singapore)</label>
            <input id="stz" required disabled={!canEdit} value={form.timezone} onChange={(e) => setForm({ ...form, timezone: e.target.value })} />
          </div>
          {canEdit && (
            <div className="row" style={{ justifyContent: "space-between" }}>
              <span className="row"><button className="primary">Save</button>{saved && <span className="small muted">Saved</span>}</span>
              <button type="button" className="danger" onClick={() => {
                if (confirm(`Delete “${form.name}” with all its cameras and history? This cannot be undone.`))
                  run(async () => { await api(`/stores/${storeId}`, { method: "DELETE" }); router.push("/"); });
              }}>Delete store</button>
            </div>
          )}
        </form>

        <div className="card">
          <h2 style={{ marginBottom: 8 }}>Cameras</h2>
          {cameras.data?.length === 0 && <p className="small muted">No cameras yet.</p>}
          {cameras.data && cameras.data.length > 0 && (
            <table>
              <tbody>
                {cameras.data.map((c) => (
                  <tr key={c.id}>
                    <td><Link href={`/stores/${storeId}/cameras/${c.id}`} style={{ color: "var(--accent)" }}>{c.name}</Link></td>
                    <td className="small muted">{c.has_stream_url ? "Stream set" : "No stream address"}</td>
                    <td style={{ textAlign: "right" }}>
                      {canEdit && <button className="link small danger" onClick={() => {
                        if (confirm(`Delete camera “${c.name}” and its history?`)) run(async () => { await api(`/cameras/${c.id}`, { method: "DELETE" }); cameras.reload(); });
                      }}>Delete</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {canEdit && (
            <form style={{ marginTop: 14 }} onSubmit={(e) => { e.preventDefault(); run(async () => {
              await api(`/stores/${storeId}/cameras`, { method: "POST", body: { name: cam.name, rtsp_url: cam.rtsp_url || null } });
              setCam({ name: "", rtsp_url: "" }); cameras.reload();
            }); }}>
              <div className="field">
                <label htmlFor="cname">Camera name</label>
                <input id="cname" required value={cam.name} onChange={(e) => setCam({ ...cam, name: e.target.value })} placeholder="Entrance" />
              </div>
              <div className="field">
                <label htmlFor="curl">Stream address (RTSP) as reachable from the store’s device, or webcam:0 for a camera plugged into it</label>
                <input id="curl" value={cam.rtsp_url} onChange={(e) => setCam({ ...cam, rtsp_url: e.target.value })} placeholder="rtsp://user:password@192.168.1.20/stream1" autoComplete="off" />
              </div>
              <button>Add camera</button>
              <p className="small muted" style={{ marginTop: 8 }}>The address is stored encrypted and sent only to this store’s devices.</p>
            </form>
          )}
        </div>

        <div className="card" style={{ gridColumn: "1 / -1" }}>
          <h2>Edge devices</h2>
          <p className="small muted" style={{ margin: "4px 0 10px" }}>
            The computer in the store that watches the cameras. Video is analysed there and never uploaded; only counts and a blurred still every few minutes are sent. A camera’s still goes to Google only if you switch on scene description for it.
          </p>
          {devices.data && devices.data.length > 0 && (
            <table>
              <thead><tr><th>Device</th><th>Status</th><th /></tr></thead>
              <tbody>
                {devices.data.map((d) => (
                  <tr key={d.id}>
                    <td>{d.name}</td>
                    <td className="small"><span className={`dot ${isOnline(d) ? "on" : ""}`} />{isOnline(d) ? "Online" : "Offline"} <span className="muted">· last seen {ago(d.last_seen_at)}</span></td>
                    <td style={{ textAlign: "right" }}>
                      {canEdit && <button className="link small danger" onClick={() => {
                        if (confirm(`Remove “${d.name}”? Its token stops working immediately.`)) run(async () => { await api(`/devices/${d.id}`, { method: "DELETE" }); devices.reload(); });
                      }}>Remove</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {created?.token && (
            <div className="notice" style={{ marginTop: 12 }}>
              <b>Token for {created.name}</b> — copy it now; it is not shown again.
              <code className="token">{created.token}</code>
              <button onClick={() => navigator.clipboard?.writeText(created.token!)}>Copy</button>{" "}
              <button onClick={() => setCreated(null)}>Done</button>
            </div>
          )}
          {canEdit && (
            <form className="row" style={{ marginTop: 14 }} onSubmit={(e) => { e.preventDefault(); run(async () => {
              setCreated(await api<Device>(`/stores/${storeId}/devices`, { method: "POST", body: { name: deviceName } }));
              setDeviceName(""); devices.reload();
            }); }}>
              <input aria-label="Device name" required value={deviceName} onChange={(e) => setDeviceName(e.target.value)} placeholder="Back-office mini PC" style={{ maxWidth: 260 }} />
              <button>Add device</button>
            </form>
          )}
        </div>
      </div>
    </Shell>
  );
}
