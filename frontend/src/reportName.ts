import { REPORT_TYPE_LABEL, type Report } from "./api";

/** A report as lists name it: "FY2026 Annual report · ITC Limited". */
export const reportName = (r: Pick<Report, "period_label" | "report_type" | "company_name">): string =>
  `${r.period_label} ${REPORT_TYPE_LABEL[r.report_type]} · ${r.company_name}`;
