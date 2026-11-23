export type ApiMode = "mock" | "http";

export const config = {
  apiMode: (import.meta.env.VITE_API_MODE ?? "mock") as ApiMode,
  apiBaseUrl: import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000",
  showMockBanner:
    (import.meta.env.VITE_SHOW_MOCK_BANNER ?? "true").toString().toLowerCase() === "true",
} as const;

export const isMockMode = (): boolean => config.apiMode === "mock";
