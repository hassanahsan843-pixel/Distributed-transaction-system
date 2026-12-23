import { zodResolver } from "@hookform/resolvers/zod";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { MemoryRouter, Route, Routes } from "react-router";
import { z } from "zod";
import type { components } from "./generated/transaction";

type Transaction = components["schemas"]["Transaction"];

const form = z.object({ amount: z.string().regex(/^\d+(\.\d{1,2})?$/, "Enter a valid amount") });
const example: Pick<Transaction, "status" | "amount"> = { status: "PENDING", amount: "100.00" };

function SendMoney() {
  const { register, handleSubmit, formState } = useForm({ resolver: zodResolver(form) });
  return (
    <form onSubmit={handleSubmit(() => undefined)} className="p-4">
      <label>
        Amount
        <input {...register("amount")} />
      </label>
      <button type="submit">Send</button>
      <p role="alert">{formState.errors.amount?.message}</p>
      <p>{`${example.status} ${example.amount}`}</p>
    </form>
  );
}

const client = new QueryClient();

export function App() {
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Routes>
          <Route path="/" element={<SendMoney />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}
