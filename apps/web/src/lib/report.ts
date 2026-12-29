// How to read a stored validation report. No UI and no other imports, so any module can use it.
/** A report stored before the full-chain rule changed (no criteria_version) recorded its full_chain by rules that
 *  did not need the PoC chain validation. Its env and behavior levels stand. Its full_chain is a past record, not a
 *  current verdict, so anything that summarises "the levels" reads it as not tested until the validation is run again. */
export const isLegacyReport = (report?: { criteria_version?: number } | null) => !!report && !report.criteria_version;
export function currentLevels<T extends { levels?: Record<string, string>; criteria_version?: number }>(report?: T | null): Record<string, string> | undefined {
  if (!report?.levels) return undefined;
  return isLegacyReport(report) ? { ...report.levels, full_chain: "NOT_TESTED" } : report.levels;
}
