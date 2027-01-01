import { useState, type ReactNode } from "react";
import {
  Activity,
  ArrowDownToLine,
  ArrowUpFromLine,
  Box,
  Boxes,
  ChevronDown,
  CirclePause,
  Cpu,
  HardDrive,
  MemoryStick,
  Network,
  Search,
  Server,
  Timer,
} from "lucide-react";
import type { SystemData, Container, Fleet, Notify } from "./api";
import { DockerControls, useDockerActions } from "./docker-controls";
import { elapsed, LoadChart, percent } from "./dashboard";

function bytes(value?: number | null) {
  if (value == null) return "—";
  const unit = Math.min(
    4,
    Math.floor(Math.log(Math.max(1, value)) / Math.log(1024)),
  );
  return (
    (value / 1024 ** unit).toLocaleString("ru-RU", {
      maximumFractionDigits: 1,
    }) +
    " " +
    ["Б", "КиБ", "МиБ", "ГиБ", "ТиБ"][unit]
  );
}
function Summary({ items }: { items: [ReactNode, string, string, string][] }) {
  return (
    <div className="metrics summaries">
      {items.map(([icon, name, value, detail], i) => (
        <div
          key={name}
          className={"tile metric " + ["iris", "aqua", "sky", "gold"][i]}
        >
          <div>
            {icon}
            {name}
          </div>
          <strong>{value}</strong>
          <small>{detail}</small>
        </div>
      ))}
    </div>
  );
}
function Unavailable({ children }: { children: ReactNode }) {
  return (
    <div className="no-counter">
      <Activity />
      <p>{children}</p>
    </div>
  );
}
export function SystemMonitor({ data }: { data?: SystemData }) {
  if (!data) return <p>Загрузка показателей…</p>;
  const { samples, cores, disk, memory, io, devices, network, interfaces } =
    data;
  const [, cpu, ram] = samples.at(-1)!;
  const diskPercent = disk?.[1] ? (100 * disk[0]) / disk[1] : null;
  return (
    <div className="monitor">
      <div className="system-line">
        <Server />
        {data.system}
        <span>Обновление каждые 2 с</span>
      </div>
      <Summary
        items={[
          [
            <Cpu />,
            "Процессор",
            percent(cpu),
            "Логических ядер · " + cores.length,
          ],
          [
            <MemoryStick />,
            "Память",
            percent(ram),
            memory
              ? bytes(memory[0]) + " из " + bytes(memory[1])
              : "Нет данных",
          ],
          [
            <HardDrive />,
            "Диск данных",
            percent(diskPercent),
            disk ? bytes(disk[0]) + " из " + bytes(disk[1]) : "Нет данных",
          ],
          [
            <Timer />,
            "Время работы",
            data.uptime == null ? "—" : elapsed(data.uptime),
            "С запуска Linux",
          ],
        ]}
      />
      <div className="monitor-grid">
        <LoadChart samples={samples} />
        <section className="tile cores">
          <div className="tilehead">
            <h2>Загрузка ядер</h2>
            <Cpu />
          </div>
          {cores.length ? (
            <div className="core-grid">
              {cores.map((v, i) => (
                <div key={i}>
                  <span>CPU {i}</span>
                  <strong>{percent(v)}</strong>
                  {v != null && (
                    <progress max={100} value={v} aria-label={"CPU " + i} />
                  )}
                </div>
              ))}
            </div>
          ) : (
            <Unavailable>Нет показателей отдельных ядер.</Unavailable>
          )}
          {data.load && (
            <div className="load-average">
              <span title="Среднее число выполняемых и ожидающих ввода-вывода задач">
                Load average
              </span>
              {data.load.map((value, i) => (
                <span key={i}>
                  {[1, 5, 15][i]} мин <strong>{value.toFixed(2)}</strong>
                </span>
              ))}
            </div>
          )}
        </section>
        <div className="tile speed">
          {interfaces.length ? (
            <>
              <LoadChart
                samples={network}
                title="Сетевой трафик"
                labels={["Вход", "Выход"]}
                throughput
              />
              <small>
                <Network />
                {interfaces.join(", ")}
              </small>
            </>
          ) : (
            <Unavailable>
              Сетевые счётчики недоступны. Для локального мониторинга запустите
              scripts/preview.cmd.
            </Unavailable>
          )}
        </div>
        <div className="tile speed">
          {devices.length ? (
            <>
              <LoadChart
                samples={io}
                title="Дисковая активность"
                labels={["Чтение", "Запись"]}
                throughput
              />
              <small>
                <HardDrive />
                {devices.join(", ")}
              </small>
            </>
          ) : (
            <Unavailable>Счётчики дисковых операций недоступны.</Unavailable>
          )}
        </div>
      </div>
      <div className="source">
        <Server />
        Показатели Linux в среде Docker. Сетевые и дисковые скорости суммируются
        по указанным устройствам.
      </div>
    </div>
  );
}

const statuses: Record<string, string> = {
  running: "Работает",
  paused: "На паузе",
  created: "Создан",
  restarting: "Перезапуск",
  exited: "Остановлен",
  dead: "Сбой",
  removing: "Удаляется",
};
function ContainerRow({
  row,
  expanded,
  toggle,
  controls,
}: {
  row: Container;
  expanded: boolean;
  toggle: () => void;
  controls: ReactNode;
}) {
  const { state, status, stats } = row;
  const up = state === "running";
  const failed = status.includes("(unhealthy)") || state === "dead";
  const exit = status.match(/Exited \((\d+)\)/)?.[1];
  const health = failed
    ? "Ошибка"
    : status.includes("(healthy)")
      ? "В норме"
      : status.includes("health: starting")
        ? "Запуск"
        : "—";
  const text = failed ? "Ошибка" : (statuses[state] ?? state);
  return (
    <div className="container-row">
      <button className="docker-grid" aria-expanded={expanded} onClick={toggle}>
        <span className="identity">
          <Box />
          <span>
            {row.name}
            <small>{row.image}</small>
          </span>
        </span>
        <span
          className={
            "state-chip " +
            (failed ? "bad" : up ? "up" : state === "exited" ? "" : "other")
          }
        >
          <i />
          {text}
        </span>
        <span className="stat-cpu">{percent(stats?.cpu ?? null)}</span>
        <span className="stat-ram">{bytes(stats?.used)}</span>
        <ChevronDown />
      </button>
      {expanded && (
        <>
          <dl className="container-details">
            <div>
              <dt>ID контейнера</dt>
              <dd>{row.id}</dd>
            </div>
            <div>
              <dt>Проект Compose</dt>
              <dd>{row.project || "—"}</dd>
            </div>
            <div>
              <dt>Сервис</dt>
              <dd>{row.service || "—"}</dd>
            </div>
            <div>
              <dt>{exit != null ? "Код завершения" : "Проверка состояния"}</dt>
              <dd>{exit ?? health}</dd>
            </div>
            {stats ? (
              <>
                <div>
                  <dt>Память / лимит</dt>
                  <dd>
                    {bytes(stats.used)} / {bytes(stats.limit)}
                  </dd>
                </div>
                <div>
                  <dt>Процессы и потоки</dt>
                  <dd>{stats.pids ?? "—"}</dd>
                </div>
                <div>
                  <dt>Сеть за время работы</dt>
                  <dd>
                    <ArrowDownToLine />
                    {bytes(stats.rx)} <ArrowUpFromLine />
                    {bytes(stats.tx)}
                  </dd>
                </div>
                <div>
                  <dt>Диск · чтение / запись</dt>
                  <dd>
                    {bytes(stats.read)} / {bytes(stats.write)}
                  </dd>
                </div>
              </>
            ) : (
              up && (
                <div>
                  <dt>Статистика</dt>
                  <dd>Пока нет данных</dd>
                </div>
              )
            )}
          </dl>
          {controls}
        </>
      )}
    </div>
  );
}

export function DockerMonitor({
  fleet,
  offline,
  refresh,
  notify,
  telegramReady,
}: {
  fleet?: Fleet;
  offline: boolean;
  refresh: () => Promise<void>;
  notify: Notify;
  telegramReady: boolean;
}) {
  const actions = useDockerActions(notify, refresh);
  const [term, search] = useState("");
  const [filter, select] = useState("all");
  const [order, sort] = useState("state");
  const [expanded, expand] = useState("");
  if (!fleet) return <p>Запрашиваем показатели Docker…</p>;
  if ("error" in fleet)
    return (
      <section className="tile">
        <h2>
          <Boxes />
          Docker
        </h2>
        <Unavailable>
          {fleet.error === "disabled"
            ? "Сбор статистики Docker отключён для этого запуска."
            : fleet.error === "stale"
              ? "Данные устарели. Проверьте Docker Desktop и перезапустите scripts/preview.cmd."
              : "Ожидаем первый снимок. Если данные не появятся, проверьте Docker Desktop и запуск scripts/monitor.py."}
        </Unavailable>
      </section>
    );
  const rows = fleet.containers;
  const active = rows.filter((r) => r.state === "running");
  const stopped = rows.filter((r) => r.state === "exited");
  const stats = active.filter((r) => r.stats);
  const cpu = stats.reduce((v, r) => v + (r.stats?.cpu ?? 0), 0);
  const memory = stats.reduce((v, r) => v + (r.stats?.used ?? 0), 0);
  const filtered = rows
    .filter(
      (r) =>
        (filter === "all" ||
          filter === r.state ||
          (filter === "other" && !["running", "exited"].includes(r.state))) &&
        [r.name, r.project, r.image, r.id, r.service].some((s) =>
          s.toLowerCase().includes(term.toLowerCase().trim()),
        ),
    )
    .sort((a, b) => {
      if (order === "cpu" || order === "used")
        return (
          (b.stats?.[order] ?? -1) - (a.stats?.[order] ?? -1) ||
          a.name.localeCompare(b.name)
        );
      if (order === "state" && a.state !== b.state)
        return (
          Number(b.state === "running") - Number(a.state === "running") ||
          a.state.localeCompare(b.state)
        );
      return a.name.localeCompare(b.name);
    });
  const summary =
    stats.length === active.length
      ? "Работающие контейнеры"
      : "С данными · " + stats.length + " из " + active.length;
  return (
    <div className="docker-view">
      <div className="system-line">
        <Boxes />
        Docker Engine {fleet.version}
        <span>
          Снимок в{" "}
          {new Date(fleet.timestamp * 1000).toLocaleTimeString("ru-RU")}
        </span>
      </div>
      <Summary
        items={[
          [
            <Box />,
            "Контейнеры",
            String(rows.length),
            "Работает · " + active.length,
          ],
          [
            <CirclePause />,
            "Остановлены",
            String(stopped.length),
            "Другие состояния · " +
              (rows.length - active.length - stopped.length),
          ],
          [
            <Cpu />,
            "CPU",
            active.some((r) => r.stats?.cpu == null) ? "—" : percent(cpu),
            summary,
          ],
          [
            <MemoryStick />,
            "Память",
            active.some((r) => r.stats?.used == null) ? "—" : bytes(memory),
            summary,
          ],
        ]}
      />
      <section className="tile fleet">
        {!fleet.control && !actions.busy && (
          <p className="warning docker-warning">
            Только просмотр. Для управления запустите локальную панель через
            scripts/preview.cmd.
          </p>
        )}
        <div className="tilehead">
          <div className="find">
            <Search />
            <input
              type="search"
              aria-label="Поиск контейнеров"
              placeholder="Имя, образ или проект"
              value={term}
              onChange={(e) => search(e.target.value)}
            />
          </div>
          <select
            value={filter}
            aria-label="Статус контейнера"
            onChange={(e) => select(e.target.value)}
          >
            <option value="all">Все статусы</option>
            <option value="running">Работают</option>
            <option value="exited">Остановлены</option>
            <option value="other">Другие состояния</option>
          </select>
          <select
            value={order}
            aria-label="Сортировка"
            onChange={(e) => sort(e.target.value)}
          >
            <option value="state">По статусу</option>
            <option value="cpu">Больше CPU</option>
            <option value="used">Больше памяти</option>
            <option value="name">По имени</option>
          </select>
        </div>
        <div className="docker-grid table-labels">
          <span>Контейнер и образ</span>
          <span>Статус</span>
          <span>CPU</span>
          <span>Память</span>
        </div>
        {filtered.map((row) => (
          <ContainerRow
            key={row.id}
            row={row}
            expanded={row.id === expanded}
            toggle={() => expand(row.id === expanded ? "" : row.id)}
            controls={
              <DockerControls
                row={row}
                actions={actions}
                available={!!fleet.control && !offline}
                telegramReady={telegramReady}
              />
            }
          />
        ))}
        {!filtered.length && (
          <Unavailable>
            {rows.length
              ? "Контейнеров с такими параметрами нет."
              : "В этом окружении нет контейнеров."}
          </Unavailable>
        )}
      </section>
      <div className="source">
        <Activity />
        Раскройте строку контейнера, чтобы настроить доступ. 100% CPU
        соответствует одному ядру.
      </div>
      {actions.dialog}
    </div>
  );
}
