import { QueryClient, QueryClientProvider, useInfiniteQuery } from "@tanstack/react-query";
import { type ReactNode, StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, NavLink } from "react-router";
import { ApiError } from "@shared/api-client/index.ts";
import { useMe } from "@shared/auth/index.tsx";
import { Button, Notice, View } from "./index.tsx";
import "./theme.css";

export function start(app: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: 5000, retry: (count, error) => count < 2 && (!(error instanceof ApiError) || error.unclear) } },
  });
  createRoot(document.getElementById("root") as HTMLElement).render(
    <StrictMode><QueryClientProvider client={client}><BrowserRouter>{app}</BrowserRouter></QueryClientProvider></StrictMode>,
  );
}

export type Link = { to: string; name: string };
export function Shell({ name, links, children }: { name: string; links: Link[]; children: ReactNode }) {
  const { user, signOut } = useMe();
  const [failed, setFailed] = useState(false);
  const leave = () => { setFailed(false); signOut().catch(() => setFailed(true)); };
  return (
    <div className="min-h-dvh">
      <a href="#content" className="sr-only focus:not-sr-only focus:absolute focus:m-2 focus:bg-sheet focus:p-3">Skip to the content</a>
      <header className="border-b border-rule bg-sheet">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-6 gap-y-2 px-4 py-3">
          <p className="font-display text-xl text-accent">DTPS <span className="text-soft">{name}</span></p>
          <div className="flex min-w-0 items-center gap-3"><span className="truncate text-sm text-soft">{user.full_name}</span><Button onClick={leave}>Sign out</Button></div>
        </div>
        <nav aria-label="Main" className="mx-auto flex max-w-6xl flex-wrap gap-x-1 px-2">
          {links.map((l) => <NavLink key={l.to} to={l.to} end={l.to === "/"} className={({ isActive }) => `inline-flex min-h-11 items-center border-b-3 px-3 ${isActive ? "border-accent font-medium" : "border-transparent text-soft hover:text-ink"}`}>{l.name}</NavLink>)}
        </nav>
      </header>
      <main id="content" tabIndex={-1} className="mx-auto max-w-6xl px-4 py-8 outline-none">{failed && <Notice tone="bad">You are still signed in, because the service did not answer. Try again.</Notice>}{children}</main>
    </div>
  );
}

type Listed<T> = { items: T[]; next_cursor?: string | null };
/** A list that loads further pages by cursor. */
export function List<T>({ name, load, empty, children, every }: { name: unknown[]; load: (cursor: string | undefined) => Promise<Listed<T>>; empty: string; children: (rows: T[]) => ReactNode; every?: number }) {
  const query = useInfiniteQuery({
    queryKey: name, queryFn: ({ pageParam }) => load(pageParam), initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined, ...(every ? { refetchInterval: every } : {}),
  });
  return (
    <View query={{ ...query, data: query.data?.pages.flatMap((p) => p.items) }} isEmpty={(rows) => rows.length === 0} empty={empty}>
      {(rows) => <div className="grid gap-4">{children(rows)}{query.hasNextPage && <div><Button busy={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>Show more</Button></div>}</div>}
    </View>
  );
}
