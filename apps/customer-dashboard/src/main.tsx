import { Route, Routes, useLocation } from "react-router";
import { Link } from "react-router";
import { Alone, Session } from "@shared/auth/index.tsx";
import { Page } from "@shared/ui/index.tsx";
import { Shell, start } from "@shared/ui/shell.tsx";
import { AccountPage, Home } from "./routes/accounts.tsx";
import { Activity, TransactionPage } from "./routes/activity.tsx";
import { Forgot, Register, Reset, Verify } from "./routes/entry.tsx";
import { Messages, Profile } from "./routes/profile.tsx";
import { SendMoney } from "./routes/send.tsx";

const links = [
  { to: "/", name: "Accounts" },
  { to: "/send", name: "Send money" },
  { to: "/activity", name: "Activity" },
  { to: "/messages", name: "Messages" },
  { to: "/profile", name: "Profile" },
];

function Inside() {
  return (
    <Session roles={["CUSTOMER"]} links={<p className="flex flex-wrap gap-x-6 gap-y-2"><Link className="underline" to="/register">Open an account</Link><Link className="underline" to="/forgot-password">Forgot your password?</Link></p>}>
      <Shell name="Banking" links={links}>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/accounts/:id" element={<AccountPage />} />
          <Route path="/send" element={<SendMoney />} />
          <Route path="/activity" element={<Activity />} />
          <Route path="/transactions/:id" element={<TransactionPage key={useLocation().pathname} />} />
          <Route path="/messages" element={<Messages />} />
          <Route path="/profile" element={<Profile />} />
          <Route path="*" element={<Page title="Page not found"><Link className="underline" to="/">Go to your accounts</Link></Page>} />
        </Routes>
      </Shell>
    </Session>
  );
}

start(
  <Routes>
    <Route path="/register" element={<Alone><Register /></Alone>} />
    <Route path="/verify-email" element={<Alone><Verify /></Alone>} />
    <Route path="/forgot-password" element={<Alone><Forgot /></Alone>} />
    <Route path="/reset-password" element={<Alone><Reset /></Alone>} />
    <Route path="*" element={<Inside />} />
  </Routes>,
);
