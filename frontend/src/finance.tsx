import {
  ArrowDownLeft,
  ArrowUpRight,
  Coins,
  MessagesSquare,
  Wallet,
} from "lucide-react";
import type { FinanceData } from "./api";
import "./finance.css";

const count = (value?: number | null) => value?.toLocaleString("ru-RU") ?? "—";
const amount = (value: string, currency: string) =>
  value.replace(".", ",") + " " + currency;
const stamp = (time: string) =>
  new Date(time).toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });

export function Finance({
  data,
  connected,
  onPeriod,
}: {
  data?: FinanceData;
  connected: boolean;
  onPeriod: (days: number) => void;
}) {
  if (!data) return <p>Загрузка данных DeepSeek…</p>;
  const { usage, balances, daily } = data;
  const peak = Math.max(1, ...daily.map((row) => row.tokens ?? 0));
  return (
    <div className="finance">
      <div className="tilehead">
        <h2>DeepSeek API</h2>
        <div className="segments" role="group" aria-label="Период">
          {[1, 7, 30].map((n) => (
            <button
              key={n}
              aria-pressed={data.days === n}
              onClick={() => onPeriod(n)}
            >
              {n === 1 ? "Сегодня" : n + " дней"}
            </button>
          ))}
        </div>
      </div>
      <section className="tile">
        <div className="tilehead">
          <h2>
            <Wallet />
            Баланс аккаунта
          </h2>
          {data.updated && (
            <time dateTime={data.updated}>Данные на {stamp(data.updated)}</time>
          )}
        </div>
        {!connected ? (
          <p>
            Выберите DeepSeek и сохраните API-ключ в разделе{" "}
            <a href="#ai">«Нейросеть»</a>. Через других провайдеров баланс
            недоступен.
          </p>
        ) : (
          <>
            {data.error ? (
              <p className="warning" role="alert">
                Не удалось обновить баланс. {data.error}{" "}
                {data.updated && "Показаны последние сохранённые данные."}
              </p>
            ) : data.available === false ? (
              <p className="warning">
                По данным DeepSeek, средств для запросов недостаточно.
              </p>
            ) : (
              !data.updated && <p>Запрашиваем баланс…</p>
            )}
            {balances.map((b) => (
              <div key={b.currency} className="funds">
                <div>
                  <small>Доступно</small>
                  <strong>{amount(b.total_balance, b.currency)}</strong>
                </div>
                <div>
                  <small>Свои средства</small>
                  {amount(b.topped_up_balance, b.currency)}
                </div>
                <div>
                  <small>Бонусы</small>
                  {amount(b.granted_balance, b.currency)}
                </div>
                <div>
                  <small>
                    Изменение {data.since && "с " + stamp(data.since)}
                  </small>
                  {b.change === null ? "—" : amount(b.change, b.currency)}
                </div>
              </div>
            ))}
            <small>
              Баланс обновляется каждые 15 минут. На него влияют пополнения,
              бонусы и все приложения аккаунта. DeepSeek не сообщает стоимость
              отдельного ответа.
            </small>
          </>
        )}
      </section>
      <section>
        <h2>Запросы бота</h2>
        <small>
          По ответам DeepSeek для всех ключей на этой установке. Дни считаются
          по времени сервера.
        </small>
        <div className="metrics">
          <div className="tile metric sky">
            <div>
              <MessagesSquare />
              Ответы API
            </div>
            <strong>{count(usage.requests)}</strong>
            <small>Со статистикой · {count(usage.known)}</small>
          </div>
          <div className="tile metric iris">
            <div>
              <Coins />
              Всего токенов
            </div>
            <strong>{count(usage.tokens)}</strong>
            <small>Вход и выход</small>
          </div>
          <div className="tile metric aqua">
            <div>
              <ArrowDownLeft />
              Входящие
            </div>
            <strong>{count(usage.prompt)}</strong>
            <small>
              Из кэша · {count(usage.cached)}
              <br />
              Без кэша · {count(usage.uncached)}
            </small>
          </div>
          <div className="tile metric sky">
            <div>
              <ArrowUpRight />
              Исходящие
            </div>
            <strong>{count(usage.completion)}</strong>
            <small>Из них на рассуждения · {count(usage.reasoning)}</small>
          </div>
        </div>
        {usage.known < usage.requests && (
          <p className="warning">
            Итог неполный. Без общего числа токенов получено ответов —{" "}
            {count(usage.requests - usage.known)}.
          </p>
        )}
        {usage.requests > 0 && (
          <small>
            Прочерк означает, что за период нет полных данных по этому
            показателю.
          </small>
        )}
      </section>
      <section className="tile">
        <h2>По дням</h2>
        {!daily.length ? (
          <p>За выбранный период пока нет данных.</p>
        ) : (
          <>
            <div className="finance-table">
              <table>
                <thead>
                  <tr>
                    <th>Дата</th>
                    <th>Ответы API</th>
                    <th>Токены</th>
                    <th>Баланс</th>
                  </tr>
                </thead>
                <tbody>
                  {daily.map((row) => (
                    <tr key={row.day}>
                      <td>{row.day.split("-").reverse().join(".")}</td>
                      <td>{count(row.requests ?? 0)}</td>
                      <td>
                        <div className="token-volume">
                          <div aria-hidden="true">
                            <div
                              style={{
                                width: ((row.tokens ?? 0) / peak) * 100 + "%",
                              }}
                            />
                          </div>
                          {count(row.tokens)}
                          {row.known !== row.requests && "*"}
                        </div>
                      </td>
                      <td>
                        {row.balance
                          ? Object.entries(row.balance).map(
                              ([currency, value]) => (
                                <div key={currency}>
                                  {amount(value, currency)}
                                </div>
                              ),
                            )
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <small>
              Для каждого дня показан последний полученный баланс.{" "}
              {usage.known < usage.requests && "* Неполные данные о токенах."}
            </small>
          </>
        )}
      </section>
    </div>
  );
}
