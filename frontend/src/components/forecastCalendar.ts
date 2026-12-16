export type ForecastMonth = { month: string; new_service: string };

export function completeForecastCalendar(rows: Record<string, string>[], calendar: ForecastMonth[]) {
  const service = new Map(calendar.map((row) => [row.month, row.new_service]));
  const present = new Set(rows.map((row) => row.month));
  const result = rows.map((row) => {
    const due = service.get(row.month);
    return due !== undefined && (row.new_service == null || row.new_service === "")
      ? { ...row, new_service: due }
      : row;
  });
  for (const month of calendar) {
    if (!present.has(month.month)) result.push({ ...month });
  }
  return result.sort((left, right) => (left.month || "9999-99").localeCompare(right.month || "9999-99"));
}
