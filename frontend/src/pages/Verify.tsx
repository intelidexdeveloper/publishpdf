import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, post } from "../api";
import { enterApp } from "../enter";
import { Button, Spinner } from "../components/Spinner";

/** Magic-link landing. The token is exchanged by an explicit POST (not on GET by the
 * server), so email link scanners that prefetch the URL can't burn the token. */
export default function Verify() {
  const [params] = useSearchParams();
  const token = params.get("token");
  const [error, setError] = useState<string | null>(token ? null : "This link is missing its token.");
  const navigate = useNavigate();
  const qc = useQueryClient();
  const started = useRef(false);
  // Someone else's link, or one not asked for in this browser: say whose account it opens first.
  const [other, setOther] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function signIn(confirmed: boolean) {
    setBusy(true);
    try {
      const r = await post<{ status: string; signup_token?: string }>("/api/auth/verify", { token, switch: confirmed });
      // (a new address: the sign-in page asks for a name and company, as after typing the code)
      if (r.status === "needs_profile") return navigate("/login", { replace: true, state: { signupToken: r.signup_token } });
      await enterApp(qc, navigate);
    } catch (e) {
      if (e instanceof ApiError && e.field === "other_account") setOther(e.detail);
      else { setOther(null); setError((e as Error).message); }
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!token || started.current) return;
    started.current = true;
    void signIn(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  if (other) return (
    <div className="auth-card">
      <h1>Is this your account?</h1>
      <p>{other}</p>
      <p>Only continue if you asked for this link. Anything you upload will go into that account's workspace.</p>
      <Button className="primary" busy={busy} busyLabel="Signing you in" onClick={() => signIn(true)}>Continue</Button>{" "}
      <Link to="/">Cancel</Link>
    </div>
  );

  return (
    <div className="auth-card">
      <h1 className="row" style={{ gap: 12 }}>{!error && <Spinner size={20} label="Signing you in" />}{error ? "Couldn't sign you in" : "Signing you in"}</h1>
      {error && (
        <>
          <p className="error">{error}</p>
          <Link to="/login">Request a new link</Link>
        </>
      )}
    </div>
  );
}
