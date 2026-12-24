import { Navigate, Route, Routes } from "react-router";
import { Session, useRole } from "@shared/auth/index.tsx";
import { Page } from "@shared/ui/index.tsx";
import { api, data } from "@shared/api-client/index.ts";
import { Analytics } from "@shared/ui/analytics.tsx";
import { Audit, TransactionAudit } from "@shared/ui/audit.tsx";
import { Models } from "@shared/ui/models.tsx";
import { Shell, start } from "@shared/ui/shell.tsx";
import { Act } from "@shared/ui/staff.tsx";
import { StaffTransaction, StaffTransactions } from "@shared/ui/transactions.tsx";
import { AccountPage, Accounts, LimitApprovals } from "./routes/accounts.tsx";
import { UserPage, Users } from "./routes/users.tsx";

function Inside() {
  const [admin, auditor] = [useRole("ADMIN"), useRole("AUDITOR")];
  const links = [...(admin ? [{ to: "/users", name: "Users" }] : []), { to: "/accounts", name: "Accounts" }, ...(admin ? [{ to: "/approvals", name: "Limit approvals" }] : []), { to: "/transactions", name: "Transactions" }, { to: "/audit", name: "Audit log" }, ...(auditor ? [{ to: "/models", name: "Risk models" }] : []), ...(admin ? [{ to: "/analytics", name: "Analytics" }] : [])];
  return (
    <Shell name="Administration" links={links}>
      <Routes>
        <Route path="/" element={<Navigate to={admin ? "/users" : "/accounts"} replace />} />
        {admin && <><Route path="/users" element={<Users />} /><Route path="/users/:id" element={<UserPage />} /><Route path="/approvals" element={<LimitApprovals />} /><Route path="/analytics" element={<Analytics />} /></>}
        <Route path="/accounts" element={<Accounts />} />
        <Route path="/accounts/:id" element={<AccountPage />} />
        <Route path="/transactions" element={<StaffTransactions />} />
        <Route path="/transactions/:id" element={<StaffTransaction actions={(t) => admin && t.can_cancel && <Act name="Cancel the transfer" danger title="Cancel this transfer?" summary="The held money becomes available to the customer again." run={(reason) => data(api.POST("/api/v1/transactions/{transaction_id}/cancel", { params: { path: { transaction_id: t.id } }, body: { reason } }))} />}>{(t) => <TransactionAudit id={t.id} />}</StaffTransaction>} />
        {auditor && <Route path="/models" element={<Models manage={false} />} />}
        <Route path="/audit" element={<Audit />} />
        <Route path="*" element={<Page title="Page not found"><p>There is no such page, or your role does not include it.</p></Page>} />
      </Routes>
    </Shell>
  );
}

start(<Session roles={["ADMIN", "AUDITOR"]}><Inside /></Session>);
