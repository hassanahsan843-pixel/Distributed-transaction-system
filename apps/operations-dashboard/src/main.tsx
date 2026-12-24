import { Navigate, Route, Routes } from "react-router";
import { api, data } from "@shared/api-client/index.ts";
import { Session, useRole } from "@shared/auth/index.tsx";
import { Page } from "@shared/ui/index.tsx";
import { Analytics } from "@shared/ui/analytics.tsx";
import { Models } from "@shared/ui/models.tsx";
import { Shell, start } from "@shared/ui/shell.tsx";
import { Act } from "@shared/ui/staff.tsx";
import { StaffTransaction, StaffTransactions } from "@shared/ui/transactions.tsx";
import { Approvals, Booking, Ledger, Reports } from "./routes/finance.tsx";
import { DeadLetters, Monitoring } from "./routes/monitoring.tsx";
import { Discrepancies, Reconciliation } from "./routes/reconciliation.tsx";
import { ReviewPage, Reviews } from "./routes/risk.tsx";

function Inside() {
  const [finance, risk, operator] = [useRole("FINANCE"), useRole("RISK"), useRole("OPERATOR")];
  const links = [
    ...(finance ? [{ to: "/ledger", name: "Ledger" }, { to: "/reconciliation", name: "Reconciliation" }, { to: "/discrepancies", name: "Discrepancies" }, { to: "/approvals", name: "Approvals" }, { to: "/booking", name: "Deposits and adjustments" }, { to: "/reports", name: "Reports" }] : []),
    ...(risk ? [{ to: "/reviews", name: "Risk reviews" }, { to: "/models", name: "Risk models" }] : []),
    ...(finance || risk ? [{ to: "/transactions", name: "Transactions" }] : []),
    ...(finance || operator ? [{ to: "/analytics", name: "Analytics" }] : []),
    ...(operator ? [{ to: "/monitoring", name: "Monitoring" }, { to: "/dead-letters", name: "Failed events" }] : []),
  ];
  return (
    <Shell name="Operations" links={links}>
      <Routes>
        <Route path="/" element={<Navigate to={links[0]?.to ?? "/none"} replace />} />
        {finance && <><Route path="/ledger" element={<Ledger />} /><Route path="/reconciliation" element={<Reconciliation />} /><Route path="/discrepancies" element={<Discrepancies />} /><Route path="/approvals" element={<Approvals />} /><Route path="/booking" element={<Booking />} /><Route path="/reports" element={<Reports />} /></>}
        {risk && <><Route path="/reviews" element={<Reviews />} /><Route path="/reviews/:id" element={<ReviewPage />} /><Route path="/models" element={<Models manage />} /></>}
        {(finance || risk) && <><Route path="/transactions" element={<StaffTransactions />} />
          <Route path="/transactions/:id" element={<StaffTransaction actions={(t) => finance && t.type === "TRANSFER" && t.status === "COMPLETED" && !t.reversal_transaction_id && <Reverse id={t.id} />} />} /></>}
        {(finance || operator) && <Route path="/analytics" element={<Analytics />} />}
        {operator && <><Route path="/monitoring" element={<Monitoring />} /><Route path="/dead-letters" element={<DeadLetters />} /></>}
        <Route path="*" element={<Page title="Page not found"><p>There is no such page, or your role does not include it.</p></Page>} />
      </Routes>
    </Shell>
  );
}

function Reverse({ id }: { id: string }) {
  return <Act name="Request a reversal" danger title="Reverse this transfer?" summary="Another person in Finance must approve it. Then the whole amount goes back to the sender." run={(reason) => data(api.POST("/api/v1/transactions/{transaction_id}/reverse", { params: { path: { transaction_id: id }, header: { "Idempotency-Key": `reverse-${id}` } }, body: { reason } }))} />;
}

start(<Session roles={["FINANCE", "RISK", "OPERATOR"]}><Inside /></Session>);
