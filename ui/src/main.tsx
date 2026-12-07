import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter } from "react-router-dom";
import { bootstrapToken } from "./api/client";
import { createQueryClient } from "./api/queryClient";
import App from "./app/App";
import ErrorBoundary from "./app/ErrorBoundary";
import "./styles/tokens.css";
import "./styles/global.css";

bootstrapToken();

const queryClient = createQueryClient();

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <ErrorBoundary>
        <QueryClientProvider client={queryClient}>
          <HashRouter>
            <App />
          </HashRouter>
        </QueryClientProvider>
      </ErrorBoundary>
    </StrictMode>,
  );
}
