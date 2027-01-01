import { useId, useState, type ReactNode } from "react";
import {
  Cpu,
  MemoryStick,
  HardDrive,
  Timer,
  Send,
  BrainCircuit,
  UserRoundCheck,
  ArrowUpRight,
  ArrowRight,
  ChevronRight,
  Check,
  AlertCircle,
  Info,
  Search,
  Server,
  MessagesSquare,
  Coins,
  type LucideIcon,
} from "lucide-react";
import type { State, EventEntry, OverviewData } from "./api";

const number = (v: number) =>
  v.toLocaleString("ru-RU", { maximumFractionDigits: 1 });
export const percent = (v: number | null) =>
  v == null ? "—" : number(v) + "%";
const gb = (v: number) => number(v / 1024 ** 3);
const timeLabel = (ts: number) =>
  new Date(ts * 1000).toLocaleTimeString("ru-RU");
export function elapsed(seconds: number) {
  const days = Math.floor(seconds / 86400);
  const clock = [
    Math.floor(seconds / 3600) % 24,
    Math.floor(seconds / 60) % 60,
    seconds % 60,
  ].map((n) => String(n).padStart(2, "0"));
  return (days ? days + " д " : "") + clock.join(":");
}

function Metric({
  icon: Icon,
  label,
  hue,
  value,
  detail,
  level,
}: {
  icon: LucideIcon;
  label: string;
  hue: string;
  value: string;
  detail?: string;
  level?: number | null;
}) {
  return (
    <section className={"tile metric " + hue}>
      <div>
        <Icon />
        {label}
      </div>
      <strong>{value}</strong>
      {detail && <span>{detail}</span>}
      {level !== undefined && (
        <div className="track">
          <svg viewBox="0 0 100 5" preserveAspectRatio="none" aria-hidden>
            <rect width={level ?? 0} height="5" fill="currentColor" />
          </svg>
        </div>
      )}
    </section>
  );
}

export function LoadChart({
  samples,
  title = "Нагрузка системы",
  labels = ["CPU", "RAM"],
  throughput = false,
}: {
  samples: OverviewData["samples"];
  title?: string;
  labels?: [string, string];
  throughput?: boolean;
}) {
  const id = useId();
  const [minutes, period] = useState(1);
  const [hover, point] = useState<number>();
  const [shown, toggle] = useState([true, true]);
  const end = samples.at(-1)![0];
  const data = samples.filter((s) => s[0] >= end - minutes * 60);
  const first = data[0][0];
  const span = Math.max(end - first, 2);
  const x = (stamp: number) => (600 * (stamp - first)) / span;
  const keys = [1, 2] as const;
  const max = Math.max(
    ...data.flatMap((s) => keys.map((k) => (shown[k - 1] ? (s[k] ?? 0) : 0))),
  );
  const unit = throughput
    ? Math.min(3, Math.floor(Math.log(Math.max(1, max)) / Math.log(1024)))
    : 0;
  const divisor = 1024 ** unit;
  const ceiling = throughput
    ? Math.max(4, Math.ceil((max * 1.08) / divisor / 4) * 4) * divisor
    : ([4, 8, 12, 20, 40, 60, 80, 100].find((n) => n >= max * 1.08) ?? 100);
  const format = (v: number | null) =>
    v == null
      ? "—"
      : throughput
        ? number(v / divisor) + " " + ["Б", "КиБ", "МиБ", "ГиБ"][unit] + "/с"
        : percent(v);
  const y = (n: number) => 160 * (1 - n / ceiling);
  const focus =
    hover === undefined
      ? undefined
      : data.reduce((a, b) =>
          Math.abs(x(a[0]) - hover) < Math.abs(x(b[0]) - hover) ? a : b,
        );
  const latest = focus ?? data.at(-1)!;
  return (
    <section className="tile load">
      <div className="tilehead">
        <h2>{title}</h2>
        <div className="segments">
          {[1, 5, 15].map((m) => (
            <button
              key={m}
              aria-pressed={minutes === m}
              onClick={() => {
                period(m);
                point(undefined);
              }}
            >
              {m} мин
            </button>
          ))}
        </div>
      </div>
      <div className="legend">
        {keys.map((k) => (
          <button
            key={k}
            className={k === 1 ? "iris" : "aqua"}
            aria-pressed={shown[k - 1]}
            onClick={() =>
              toggle(
                shown.map((v, i) =>
                  i === k - 1 ? !v : !shown[i] && shown[k - 1] ? true : v,
                ),
              )
            }
          >
            <i />
            {labels[k - 1]} <strong>{format(latest[k])}</strong>
          </button>
        ))}
        {focus && <time>{timeLabel(focus[0])}</time>}
      </div>
      <div
        className="plot"
        onPointerMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          point(((e.clientX - rect.left) / rect.width) * 600);
        }}
        onPointerLeave={() => point(undefined)}
        onPointerCancel={() => point(undefined)}
      >
        <div className="scale">
          {[4, 3, 2, 1, 0].map((i) => (
            <span key={i}>
              {(ceiling * i) / 4 / divisor}
              {throughput ? "" : "%"}
            </span>
          ))}
        </div>
        <svg
          viewBox="0 0 600 160"
          preserveAspectRatio="none"
          role="img"
          aria-label={title}
        >
          {[0, 40, 80, 120, 160].map((h) => (
            <line
              key={h}
              x2={600}
              y1={h}
              y2={h}
              stroke="#343440"
              strokeDasharray="3 4"
            />
          ))}
          {keys.map((k) => {
            if (!shown[k - 1]) return null;
            const segments: string[][] = [];
            let segment: string[] = [];
            for (const s of data) {
              const value = s[k];
              if (value === null) {
                segment = [];
                continue;
              }
              if (!segment.length) segments.push(segment);
              segment.push(x(s[0]) + "," + y(value));
            }
            const color = k === 1 ? "#ad90ff" : "#4ad4bd";
            return (
              <g key={k}>
                <defs>
                  <linearGradient id={id + "fill" + k} x2="0" y2="1">
                    <stop stopColor={color} stopOpacity=".28" />
                    <stop offset="1" stopColor={color} stopOpacity=".015" />
                  </linearGradient>
                </defs>
                {segments.map((points, i) => (
                  <g key={i}>
                    <polygon
                      points={
                        points.join(" ") +
                        " " +
                        points.at(-1)!.split(",")[0] +
                        ",160 " +
                        points[0].split(",")[0] +
                        ",160"
                      }
                      fill={"url(#" + id + "fill" + k + ")"}
                    />
                    <polyline
                      vectorEffect="non-scaling-stroke"
                      points={points.join(" ")}
                      fill="none"
                      stroke={color}
                      strokeWidth={2.25}
                      strokeLinejoin="round"
                      strokeLinecap="round"
                    />
                  </g>
                ))}
                {latest[k] != null && (
                  <circle
                    cx={x(latest[0])}
                    cy={y(latest[k])}
                    r={4.2}
                    fill={color}
                    stroke="#181922"
                    strokeWidth={1.6}
                  />
                )}
              </g>
            );
          })}
          {focus && (
            <line
              x1={x(focus[0])}
              x2={x(focus[0])}
              y2={160}
              stroke="#ffffff55"
              strokeDasharray="3 3"
            />
          )}
        </svg>
        {data.length < 2 && (
          <span className="collect">Собираем первые показатели…</span>
        )}
        <div className="times">
          {data.length > 1 &&
            [0, 1, 2, 3, 4].map((i) => (
              <span key={i}>{timeLabel(first + (span * i) / 4)}</span>
            ))}
        </div>
      </div>
    </section>
  );
}

function EventRows({ entries }: { entries: EventEntry[] }) {
  return (
    <div className="event-list">
      {entries.map((e) => {
        const Icon =
          e.kind === "ok" ? Check : e.kind === "error" ? AlertCircle : Info;
        return (
          <div className="entry" key={e.id}>
            <span className={"event-icon " + e.kind}>
              <Icon />
            </span>
            <span>{e.label}</span>
            <time dateTime={e.created}>
              {e.created.slice(8, 10)}.{e.created.slice(5, 7)} ·{" "}
              {e.created.slice(11, 19)}
            </time>
          </div>
        );
      })}
    </div>
  );
}

export function Journal({ events }: { events?: EventEntry[] }) {
  const [kind, filter] = useState("");
  const [term, search] = useState("");
  const entries = events?.filter(
    (e) =>
      (!kind || e.kind === kind) &&
      e.label.toLowerCase().includes(term.trim().toLowerCase()),
  );
  return (
    <section className="tile journal">
      <div className="tilehead">
        <div className="find">
          <Search />
          <input
            type="search"
            aria-label="Поиск по событиям"
            placeholder="Поиск по событиям"
            value={term}
            onChange={(e) => search(e.target.value)}
          />
        </div>
        <select
          aria-label="Тип события"
          value={kind}
          onChange={(e) => filter(e.target.value)}
        >
          <option value="">Все события</option>
          <option value="ok">Успешные</option>
          <option value="info">Информация</option>
          <option value="error">Ошибки</option>
        </select>
      </div>
      {entries?.length ? (
        <EventRows entries={entries} />
      ) : (
        <p>{!entries ? "Загрузка…" : "События не найдены"}</p>
      )}
      <small>
        В журнале хранятся 100 последних событий. Время указано по часовому
        поясу приложения.
      </small>
    </section>
  );
}

export function Dashboard({
  state,
  online,
  status,
  control,
}: {
  state: State;
  online: boolean;
  status: string;
  control: ReactNode;
}) {
  const data = state.overview;
  if (!data) return <p>Загрузка показателей…</p>;
  const { memory, disk, samples, usage } = data;
  const [, cpu, ram] = samples.at(-1)!;
  const stats = (pair: typeof memory) =>
    pair
      ? { value: gb(pair[0]), detail: "из " + gb(pair[1]) + " ГиБ" }
      : { value: "—" };
  const services = [
    [Send, "Telegram", status, online, "telegram"],
    [
      BrainCircuit,
      "Нейросеть",
      state.aiError ? "Ошибка" : state.hasKey ? "Настроена" : "Нет ключа",
      state.hasKey && !state.aiError,
      "ai",
    ],
    [
      UserRoundCheck,
      "Секретарь",
      state.secretaryError
        ? "Ошибка"
        : online && state.secretary?.enabled
          ? "Подключён"
          : "Отключён",
      online && state.secretary?.enabled && !state.secretaryError,
      "telegram",
    ],
  ] as const;
  return (
    <div className="overview">
      {(!state.hasPassword || !state.hasToken || !state.hasKey) && (
        <div className="tile setup-guide">
          <h2>Настройка вашей платформы</h2>
          <small>
            У этой копии собственные бот, владелец и данные. Подключите бота из
            @BotFather и подтвердите привязку в личном чате.
          </small>
          <div className="op-actions">
            {!state.hasToken && (
              <a className="soft" href="#telegram">
                Подключить бота
              </a>
            )}
            {!state.hasPassword && (
              <a className="soft" href="#access">
                Задать пароль
              </a>
            )}
            {!state.hasKey && (
              <a className="soft" href="#ai">
                Подключить нейросеть
              </a>
            )}
          </div>
        </div>
      )}
      <div className="metrics">
        <Metric
          icon={Cpu}
          label="Процессор"
          hue="iris"
          value={percent(cpu)}
          level={cpu}
        />
        <Metric
          icon={MemoryStick}
          label="Память"
          hue="aqua"
          {...stats(memory)}
          level={ram}
        />
        <Metric
          icon={HardDrive}
          label="Диск"
          hue="sky"
          {...stats(disk)}
          level={disk ? (disk[0] / disk[1]) * 100 : null}
        />
        <Metric
          icon={Timer}
          label="Время работы"
          hue="amber"
          value={elapsed(data.uptime)}
        />
      </div>
      <div className="dashboard-grid">
        <LoadChart samples={samples} />
        <section className="tile companion">
          <div className="cover">
            <img src="/assistant.png" alt="" />
            <h2>Telegram-бот</h2>
            {state.hasToken && !state.pairing ? (
              <>
                <small>@{state.config.username}</small>
                {control}
              </>
            ) : (
              <a className="primary" href="#telegram">
                {state.pairing ? "Подтвердить" : "Подключить"}
                <ArrowUpRight />
              </a>
            )}
          </div>
          <div className="services">
            {services.map(([Icon, title, label, good, page]) => (
              <a key={title} href={"#" + page}>
                <Icon />
                {title}
                <span
                  className={good ? "green" : label === "Ошибка" ? "red" : ""}
                >
                  <i />
                  {label}
                </span>
                <ChevronRight />
              </a>
            ))}
          </div>
        </section>
        <section className="tile recent">
          <div className="tilehead">
            <h2>Последние события</h2>
            <a href="#events">
              Все события <ArrowRight />
            </a>
          </div>
          <EventRows entries={data.events} />
        </section>
        <section className="tile usage">
          <div className="tilehead">
            <h2>Нейросеть</h2>
            <a href="#ai">
              Настроить <ArrowUpRight />
            </a>
          </div>
          <small>
            Сегодня,{" "}
            {new Date(data.day + "T12:00").toLocaleDateString("ru-RU", {
              day: "numeric",
              month: "long",
            })}
          </small>
          <div className="totals">
            <div>
              <span>
                <MessagesSquare />
                Запросы
              </span>
              <strong>{number(usage.requests)}</strong>
              {!!state.config.daily_requests && (
                <small>из {number(state.config.daily_requests)}</small>
              )}
            </div>
            <div>
              <span>
                <Coins />
                Токены
              </span>
              <strong>{number(usage.tokens)}</strong>
            </div>
          </div>
        </section>
      </div>
      <div className="source">
        <Server />
        {data.docker ? "Среда Docker · " : ""}CPU и память системы, диск с
        данными и время работы панели
      </div>
    </div>
  );
}
