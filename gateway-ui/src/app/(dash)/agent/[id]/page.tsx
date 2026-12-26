"use client";

import { useParams } from "next/navigation";
import { AgentChat } from "@/components/agent-chat";

export default function AgentRunPage() {
  const { id } = useParams<{ id: string }>();
  return <AgentChat runId={id} />;
}
