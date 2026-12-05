import type { Metadata } from "next";

import { AuthShell } from "@/components/auth/auth-shell";
import { McpConsent } from "@/components/auth/mcp-consent";

export const metadata: Metadata = {
  title: "Connect to Nodum",
  robots: { index: false, follow: false },
};

export default async function McpAuthorizePage({
  searchParams,
}: {
  searchParams: Promise<{ request_id?: string | string[]; error?: string | string[] }>;
}) {
  const { request_id, error } = await searchParams;
  const requestId = typeof request_id === "string" && /^[A-Za-z0-9_-]{43}$/.test(request_id)
    ? request_id
    : null;
  return (
    <AuthShell>
      <McpConsent requestId={requestId} signInFailed={error === "oauth"} />
    </AuthShell>
  );
}
