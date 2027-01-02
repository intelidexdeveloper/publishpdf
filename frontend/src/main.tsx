import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { ApiError } from "./api";
import App from "./App";
import { firstRenderIsPrerendered } from "./enter";
import { initTheme } from "./theme";
import "./brand/brand-tokens.css";
import "./styles.css";
import "./ux-b.css";
import "./billing.css";
import "./theme-intelidex.css";
import "./guide.css";

// Light or dark: index.html already set it before the first paint; from here on follow the device and other tabs.
initTheme();

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // A server hiccup (a 502 while it is busy) is tried again quietly, a little later each time,
      // before anything is shown; a "no" from the server (4xx) is not.
      retry: (count, err) => !(err instanceof ApiError && err.status < 500) && count < 3,
      retryDelay: (n) => Math.min(8000, 1000 * 2 ** n),
      refetchOnWindowFocus: false,
    },
  },
});

const app = (
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>
);
const root = document.getElementById("root")!;
// The English home page (/en-us/), /pricing and the policy pages arrive prerendered: attach to that HTML instead of redrawing it.
// Any other first render replaces the prerendered HTML (React never removes HTML it didn't
// attach to, so it would stay on screen with the app drawn below it).
if (root.hasChildNodes() && firstRenderIsPrerendered(window.location.pathname)) ReactDOM.hydrateRoot(root, app);
else ReactDOM.createRoot(root).render(app);
