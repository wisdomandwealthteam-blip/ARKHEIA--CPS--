// Shared consumer notices; these describe the implemented account-data checks.
export const SCOPE_NOTICE = "ClearCheck™ performs automated timeline, balance, and account-status consistency checks on the account data you enter. It is operated by Aspects Media Group LLC. Neither ClearCheck™ nor Aspects Media Group LLC is a law firm or provides legal advice, legal representation, financial or tax advice, or credit-repair services. Results are informational only.";

export const PRIVACY_NOTICE = "Account numbers are masked in your browser before submission. For numbers longer than four characters, the final four remain visible. Your name, email (if provided), optional SSN last four, and the account details you enter are sent to the service. This is account-number masking, not full-document or full-identity redaction.";

export const REPORT_NOTICE = "Findings reflect fixed-rule checks of the dates, balances, and statuses you submitted. No findings means only that these configured checks found no inconsistencies; it is not confirmation that the data is complete or correct, legal clearance, or advice to sign, borrow, lend, or repair credit. Use the findings to ask informed questions or organize information for a qualified professional.";

export const CHECK_ID_NOTICE = "The Check ID is derived from a SHA-256 hash of the submitted account-data payload. It is a content-derived identifier, not a cryptographic signature, signed receipt, or independent proof that the underlying data is true.";

export const TERMS_NOTICE = "No Legal, Financial, or Tax Advice (Non-UPL Notice): ClearCheck™ and the account-consistency workflow powered by ARKHEIA DVE™ are automated account-data verification tools operated by Aspects Media Group LLC. Neither ClearCheck™ nor Aspects Media Group LLC is a law firm, licensed attorney, financial advisor, or credit-repair organization. Neither ClearCheck™ nor Aspects Media Group LLC provides legal representation or credit-repair services. Output—including consistency flags and SHA-256-derived Check IDs—is strictly informational. It does not constitute legal advice, a legal opinion on contract enforceability, financial or tax advice, or a substitute for consultation with a qualified professional, including an attorney licensed in your jurisdiction.";

export function ClearCheckScopeNotice({ privacy = false }) {
  return (
    <aside aria-label="ClearCheck verification scope" className="rounded border border-signal/25 bg-signal/5 p-4 text-sm leading-relaxed text-ink/75">
      <p><strong className="font-display text-ink">Verification scope &amp; informational use: </strong>{SCOPE_NOTICE}</p>
      {privacy && <p className="mt-3 text-xs leading-relaxed text-ink/65">{PRIVACY_NOTICE}</p>}
    </aside>
  );
}

export function ClearCheckReportNotice() {
  return (
    <aside aria-label="ClearCheck report limitations" className="rounded border border-signal/25 bg-signal/5 p-4 text-sm leading-relaxed text-ink/75">
      <p className="font-display font-semibold text-ink">Automated Account Timeline, Balance &amp; Status Consistency Report</p>
      <p className="mt-2">{REPORT_NOTICE}</p>
      <p className="mt-3 text-xs leading-relaxed text-ink/65">{SCOPE_NOTICE}</p>
      <p className="mt-3 text-xs leading-relaxed text-ink/65">{CHECK_ID_NOTICE}</p>
    </aside>
  );
}

export function ClearCheckFooterNotice() {
  return (
    <section id="clearcheck-terms" aria-labelledby="clearcheck-terms-heading" className="mx-auto max-w-5xl text-left">
      <h2 id="clearcheck-terms-heading" className="font-display text-sm font-semibold text-ink">ClearCheck™ — Informational Use &amp; Terms Disclosure</h2>
      <p className="mt-3 text-sm leading-relaxed text-ink/75">{TERMS_NOTICE}</p>
      <p className="mt-3 text-xs leading-relaxed text-ink/60">{PRIVACY_NOTICE}</p>
      <p className="mt-3 text-xs leading-relaxed text-ink/60">{CHECK_ID_NOTICE}</p>
    </section>
  );
}
