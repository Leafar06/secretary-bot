export type Config = {
  name: string;
  prompt: string;
  owner_prompt: string;
  secretary_prompt: string;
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
export type State = {
  hasPassword: boolean;
  initialPassword: boolean;
  recentCode: boolean;
  config: Config;
  hasKey: boolean;
  hasToken: boolean;
  pairing: { bot: string; username: string; url: string } | null;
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
