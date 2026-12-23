import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import Settings from "./Settings";

vi.mock("../api/client", () => ({
  api: { listSettings: vi.fn(), updateSettings: vi.fn(), testTelegram: vi.fn() },
}));

const { api } = await import("../api/client");

it("zeigt Zugangsdaten nur als gesetzt/nicht gesetzt, ohne Eingabefeld", async () => {
  api.listSettings.mockResolvedValue([
    { key: "telegram_bot_token", value: null, is_secret: true, is_set: true, category: "telegram" },
    { key: "catawiki_cookie_header", value: null, is_secret: true, is_set: false, category: "catawiki" },
    { key: "telegram_chat_id", value: "4711", is_secret: false, is_set: null, category: "telegram", value_length: 4 },
  ]);
  const { container } = render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <Settings />
    </QueryClientProvider>,
  );

  expect(await screen.findByText("TELEGRAM_BOT_TOKEN")).toBeInTheDocument();
  expect(screen.getAllByText("gesetzt")).toHaveLength(1);
  expect(screen.getAllByText("nicht gesetzt")).toHaveLength(3);
  expect(screen.getByDisplayValue("4711")).toBeInTheDocument();
  expect(container.querySelector('input[type="password"]')).toBeNull();
});
