import { REPORT_TYPE_LABEL, type Report } from "./api";

/** A report as lists name it: "FY2026 Annual report · ITC Limited". A general document (a
 *  manual, a resume, a letter) has no period of its own: "Document · Xfer Records". */
export const reportName = (r: Pick<Report, "period_label" | "report_type" | "company_name">): string =>
  r.report_type === "general"
    ? `${REPORT_TYPE_LABEL[r.report_type]} · ${r.company_name}`
    : `${r.period_label} ${REPORT_TYPE_LABEL[r.report_type]} · ${r.company_name}`;

/** A report's heading: "Q2 FY2026 Quarterly results"; a general document is headed by who it's
 *  from ("Maya Rao"), never "FY2026 Document". */
export const reportTitle = (r: Pick<Report, "period_label" | "report_type" | "company_name">): string =>
  r.report_type === "general" ? r.company_name : `${r.period_label} ${REPORT_TYPE_LABEL[r.report_type]}`;
