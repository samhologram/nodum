"use client";

import { useMutation, useQuery } from "@tanstack/react-query";

import { mcpApi } from "@/lib/api/endpoints";
import { useAuthStore } from "@/lib/stores/auth-store";

import { AuthForm } from "./auth-form";

export function McpConsent({ requestId, signInFailed }: { requestId: string | null; signInFailed: boolean }) {
  const { status, user } = useAuthStore();
  const consent = useQuery({
    queryKey: ["mcp-oauth-request", requestId, user?.id],
    queryFn: () => mcpApi.oauthRequest(requestId!),
    enabled: Boolean(requestId && status === "authenticated"),
    retry: false,
  });
  const answer = useMutation({
    mutationFn: (decision: "allow" | "deny") => mcpApi.answerOAuthRequest(requestId!, decision),
    onSuccess: ({ redirect_uri }) => window.location.assign(redirect_uri),
  });

  if (!requestId || consent.isError) {
    return <p role="alert" className="text-[var(--mk-muted)]">This connection request expired. Start again from your MCP client.</p>;
  }
  if (status === "anonymous") {
    return (
      <>
        {signInFailed && <p role="alert" className="mb-3 text-[#ff6b81]">Google sign-in failed. Try again.</p>}
        <AuthForm mode="login" mcpRequest={requestId} />
      </>
    );
  }
  if (!consent.data) return <p role="status" className="text-[var(--mk-muted)]">Loading connection request…</p>;

  return (
    <div className="mk-in">
      <h1 className="mk-display text-[2rem] tracking-[-0.03em]">Connect to Nodum</h1>
      <p className="mt-2 break-words text-[0.9375rem] text-[var(--mk-muted)]">
        <strong>{consent.data.client_name}</strong> ({consent.data.redirect_host}) is requesting access
        to the Nodum account <strong>{user?.email}</strong>.
      </p>
      <p className="mt-4 text-[0.9375rem] text-[var(--mk-muted)]">
        This client can read, create, edit and delete notes and vaults you own through the MCP.
        You can revoke its access in Settings → MCP.
      </p>
      {!consent.data.oauth_enabled && (
        <p className="mt-4 text-[0.9375rem] text-[var(--mk-muted)]">
          Enable OAuth in Settings → MCP and then return to this tab.{" "}
          <a href="/vault" target="_blank" rel="noopener noreferrer" className="underline">
            Open Nodum
          </a>
        </p>
      )}
      {answer.isError && (
        <p role="alert" className="mt-4 text-[#ff6b81]">Could not complete the request. Reconnect from your MCP client.</p>
      )}
      <div className="mt-8 flex flex-wrap gap-3">
        <button className="mk-btn mk-btn--primary flex-1" disabled={!consent.data.oauth_enabled || answer.isPending || answer.isSuccess} onClick={() => answer.mutate("allow")}>
          Allow access
        </button>
        <button className="mk-btn mk-btn--ghost flex-1" disabled={answer.isPending || answer.isSuccess} onClick={() => answer.mutate("deny")}>
          Deny
        </button>
      </div>
    </div>
  );
}
