import { useState, type ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { count } from "../lib/format";
import { Button, Card, Table } from "./ui";

export interface Series {
  key: string;
  label: string;
  color: string;
}

type Row = Record<string, string | number>;

const tick = { fill: "var(--muted)", fontSize: 12 };
const tooltip = {
  contentStyle: { background: "var(--raised)", border: "1px solid var(--line)", borderRadius: 6, fontSize: 12 },
  labelStyle: { color: "var(--ink)" },
  itemStyle: { color: "var(--ink)" },
  // Keep the legend's order instead of sorting by name.
  itemSorter: () => 0,
};

/** A chart with its legend and a table of the same numbers. */
export function ChartCard({ title, note, data, category, series, kind = "bar", stacked = false }: {
  title: string;
  note?: ReactNode;
  data: Row[];
  category: { key: string; label: string };
  series: Series[];
  kind?: "bar" | "line";
  stacked?: boolean;
}) {
  const [asTable, setAsTable] = useState(false);
  const axes = (
    <>
      <CartesianGrid vertical={false} stroke="var(--line)" />
      <XAxis dataKey={category.key} tick={tick} tickLine={false} axisLine={{ stroke: "var(--axis)" }} minTickGap={8} />
      <YAxis allowDecimals={false} tick={tick} tickLine={false} axisLine={false} width={44} />
    </>
  );
  return (
    <Card title={title} note={note}
      actions={<Button aria-pressed={asTable} onClick={() => setAsTable(!asTable)}>{asTable ? "Chart" : "Table"}</Button>}>
      {series.length > 1 && !asTable && (
        <ul className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
          {series.map((item) => (
            <li key={item.key} className="flex items-center gap-1.5">
              <span aria-hidden className="size-2.5 rounded-sm" style={{ background: item.color }} />
              {item.label}
            </li>
          ))}
        </ul>
      )}
      {asTable ? (
        <div className="max-h-64 overflow-y-auto">
          <Table caption={title} head={[category.label, ...series.map((item) => item.label)]}>
            {data.map((row, index) => (
              <tr key={index}>
                <td>{row[category.key]}</td>
                {series.map((item) => <td key={item.key}>{count(Number(row[item.key]))}</td>)}
              </tr>
            ))}
          </Table>
        </div>
      ) : (
        <div className="h-56" role="img" aria-label={`${title}. Use the Table button for the numbers.`}>
          <ResponsiveContainer width="100%" height="100%">
            {kind === "line" ? (
              <LineChart data={data} margin={{ top: 4, right: 8, left: 0, bottom: 0 }}>
                {axes}
                <Tooltip {...tooltip} />
                {series.map((item) => (
                  <Line key={item.key} dataKey={item.key} name={item.label} stroke={item.color} strokeWidth={2}
                    dot={false} isAnimationActive={false} />
                ))}
              </LineChart>
            ) : (
              <BarChart data={data} margin={{ top: 4, right: 8, left: 0, bottom: 0 }} barGap={2}>
                {axes}
                <Tooltip {...tooltip} cursor={{ fill: "var(--raised)", stroke: "none" }} />
                {series.map((item, index) => (
                  <Bar key={item.key} dataKey={item.key} name={item.label} fill={item.color} maxBarSize={24}
                    stackId={stacked ? "stack" : undefined} stroke={stacked ? "var(--surface)" : undefined} strokeWidth={stacked ? 2 : 0}
                    radius={!stacked || index === series.length - 1 ? [4, 4, 0, 0] : 0} isAnimationActive={false} />
                ))}
              </BarChart>
            )}
          </ResponsiveContainer>
        </div>
      )}
    </Card>
  );
}
