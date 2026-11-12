"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [form, setForm] = useState({ email: "", password: "", org_name: "" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value });

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api(`/auth/${mode}`, {
        method: "POST",
        body: mode === "login" ? { email: form.email, password: form.password } : form,
      });
      router.push("/");
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="auth">
      <div className="brand" style={{ padding: 0, marginBottom: 18 }}><i />Retail Vision</div>
      <form className="card" onSubmit={submit}>
        <h1 style={{ marginBottom: 16 }}>{mode === "login" ? "Sign in" : "Create your account"}</h1>
        {mode === "signup" && (
          <div className="field">
            <label htmlFor="org">Company name</label>
            <input id="org" required value={form.org_name} onChange={set("org_name")} />
          </div>
        )}
        <div className="field">
          <label htmlFor="email">Email</label>
          <input id="email" type="email" required autoComplete="email" value={form.email} onChange={set("email")} />
        </div>
        <div className="field">
          <label htmlFor="password">Password</label>
          <input id="password" type="password" required minLength={mode === "signup" ? 8 : undefined}
            autoComplete={mode === "login" ? "current-password" : "new-password"} value={form.password} onChange={set("password")} />
        </div>
        {error && <p className="err" style={{ marginBottom: 10 }}>{error}</p>}
        <button className="primary" disabled={busy} style={{ width: "100%" }}>
          {mode === "login" ? "Sign in" : "Create account"}
        </button>
      </form>
      <p className="small muted" style={{ marginTop: 14, textAlign: "center" }}>
        {mode === "login" ? "New here? " : "Already have an account? "}
        <button className="link" onClick={() => { setMode(mode === "login" ? "signup" : "login"); setError(null); }}>
          {mode === "login" ? "Create an account" : "Sign in"}
        </button>
      </p>
    </div>
  );
}
