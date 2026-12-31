export type AlertRules = {
  enabled: boolean;
  cpu: number | null;
  memory: number | null;
  disk: number | null;
  stopped: boolean;
  unhealthy: boolean;
  missing: boolean;
  recovery: boolean;
  delay: number;
};
export type Config = {
  alerts: AlertRules;
  name: string;
  prompt: string;
  owner_prompt: string;
  secretary_prompt: string;
  admin_enabled: boolean;
  admin_sources: "all" | "server" | "docker";
  admin_ai: boolean;
  admin_private: boolean;
  admin_prompt: string;
  welcome: string;
  username: string;
  model: string;
  context: number;
  owner_username: string;
  provider: string;
  protocol: string;
  base_url: string;
  daily_requests: number;
  temperature: number;
  max_tokens: number;
  limit: number;
};
export type EventEntry = {
  id: number;
  created: string;
  kind: string;
  label: string;
};
export type OverviewData = {
  samples: [number, number | null, number | null][];
  disk: [number, number] | null;
  memory: [number, number] | null;
  uptime: number;
  docker: boolean;
  usage: { requests: number; tokens: number };
  day: string;
  events: EventEntry[];
};
export type SystemData = Pick<OverviewData, "samples" | "disk" | "memory"> & {
  network: OverviewData["samples"];
  io: OverviewData["samples"];
  interfaces: string[];
  devices: string[];
  cores: (number | null)[];
  system: string;
  uptime: number | null;
  load: number[] | null;
};
export type Container = {
  target?: string;
  access?: "view" | "panel" | "both";
  id: string;
  name: string;
  project: string;
  service: string;
  image: string;
  state: string;
  status: string;
  stats: Record<
    "cpu" | "used" | "limit" | "rx" | "tx" | "pids" | "read" | "write",
    number | null
  > | null;
};
export type Fleet =
  | { error: "disabled" | "stale" | "missing" }
  | {
      containers: Container[];
      control?: boolean;
      version: string;
      timestamp: number;
    };
export type State = {
  alertStatus?: {
    active: string[];
    pending: number;
    checked: number | null;
    error: string;
    dockerError: string | null;
  };
  monitor?: SystemData;
  fleet?: Fleet;
  preview: boolean;
  overview?: OverviewData;
  events?: EventEntry[];
  hasPassword: boolean;
  initialPassword: boolean;
  recentCode: boolean;
  telegramProofRequired: boolean;
  config: Config;
  hasKey: boolean;
  hasToken: boolean;
  pairing: { bot: string; username: string; url: string | null } | null;
  status: "on" | "off" | "retry";
  error: string;
  canJoin: boolean | null;
  canRead: boolean | null;
  canConnect: boolean | null;
  secretary: { enabled: boolean; canReply: boolean; canRead: boolean } | null;
  secretaryError: string;
  aiError: string;
};
export type Notify = (text: string, error?: boolean) => void;
export class LoginRequired extends Error {}
export async function api<T = unknown>(
  path: string,
  body?: unknown,
): Promise<T> {
  const response = await fetch("/api/" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-Secretary": "panel", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).catch(() => {
    throw new Error("Не удалось связаться с локальным сервером.");
  });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && !["login", "password-login"].includes(path))
    throw new LoginRequired();
  if (!response.ok)
    throw new Error(data.detail || "Ошибка сервера. Повторите попытку.");
  return data;
}
