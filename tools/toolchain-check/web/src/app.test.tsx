import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { App } from "./app";

test("routing, form validation and generated types work together", async () => {
  render(<App />);
  expect(screen.getByText("PENDING 100.00")).toBeDefined();
  fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "abc" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByText("Enter a valid amount")).toBeDefined();
});
