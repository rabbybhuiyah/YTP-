"use client";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Shell } from "@/components/Shell";
import { api, type Store } from "@/lib/api";
import { useApi } from "@/lib/useApi";

export default function Home() {
  const router = useRouter();
  const stores = useApi<Store[]>("/stores");
  const [name, setName] = useState("");
  const [timezone, setTimezone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (stores.data && stores.data.length > 0) router.replace(`/stores/${stores.data[0].id}`);
  }, [stores.data, router]);

  if (!stores.data || stores.data.length > 0) return null;

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const store = await api<Store>("/stores", { method: "POST", body: { name, timezone } });
      router.push(`/stores/${store.id}/settings`);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  return (
    <Shell>
      <div className="head"><h1>Add your first store</h1></div>
      <form className="card" style={{ maxWidth: 420 }} onSubmit={create}>
        <div className="field">
          <label htmlFor="name">Store name</label>
          <input id="name" required value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="tz">Timezone</label>
          <input id="tz" required value={timezone} onChange={(e) => setTimezone(e.target.value)} />
        </div>
        {error && <p className="err" style={{ marginBottom: 10 }}>{error}</p>}
        <button className="primary">Create store</button>
      </form>
    </Shell>
  );
}
