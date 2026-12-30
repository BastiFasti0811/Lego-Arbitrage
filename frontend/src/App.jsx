import { Suspense, lazy, useEffect, useState } from "react";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { api } from "./api/client";
import AppLayout from "./layouts/AppLayout";
import { ToastProvider } from "./components/Toast";

const Start = lazy(() => import("./pages/Start"));
const LiveFeed = lazy(() => import("./pages/LiveFeed"));
const AuctionWatch = lazy(() => import("./pages/AuctionWatch"));
const DealChecker = lazy(() => import("./pages/DealChecker"));
const Inventar = lazy(() => import("./pages/Inventar"));
const Anpassungen = lazy(() => import("./pages/Anpassungen"));
const ValuationLog = lazy(() => import("./pages/ValuationLog"));
const Etiketten = lazy(() => import("./pages/Etiketten"));
const History = lazy(() => import("./pages/History"));
const Versand = lazy(() => import("./pages/Versand"));
const Settings = lazy(() => import("./pages/Settings"));
const Login = lazy(() => import("./pages/Login"));

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchInterval: 30_000,
      staleTime: 10_000,
    },
  },
});

function AuthGuard({ children }) {
  const [status, setStatus] = useState("checking"); // "checking" | "authenticated" | "unauthenticated"

  useEffect(() => {
    api
      .checkAuth()
      .then(() => setStatus("authenticated"))
      .catch(() => setStatus("unauthenticated"));
  }, []);

  if (status === "checking") {
    return (
      <div className="min-h-screen bg-bg-primary flex items-center justify-center">
        <div className="h-8 w-8 border-2 border-lego-yellow border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }

  if (status === "unauthenticated") {
    return <Navigate to="/login" replace />;
  }

  return children;
}

export default function App() {
  const basename = (import.meta.env.BASE_URL || "/").replace(/\/$/, "") || "/";

  return (
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
      <BrowserRouter basename={basename}>
        <Suspense
          fallback={
            <div className="min-h-screen bg-bg-primary flex items-center justify-center">
              <div className="h-8 w-8 border-2 border-lego-yellow border-t-transparent rounded-full animate-spin" />
            </div>
          }
        >
          <Routes>
            <Route path="/login" element={<Login />} />
            {/* Druckansicht ohne App-Rahmen */}
            <Route path="/etiketten" element={<AuthGuard><Etiketten /></AuthGuard>} />
            <Route
              element={
                <AuthGuard>
                  <AppLayout />
                </AuthGuard>
              }
            >
              <Route index element={<Navigate to="/start" replace />} />
              <Route path="start" element={<Start />} />
              <Route path="feed" element={<LiveFeed />} />
              <Route path="auctions" element={<AuctionWatch />} />
              <Route path="checker" element={<DealChecker />} />
              <Route path="inventar" element={<Inventar />} />
              <Route path="anpassungen" element={<Anpassungen />} />
              <Route path="protokoll" element={<ValuationLog />} />
              <Route path="history" element={<History />} />
              <Route path="versand" element={<Versand />} />
              <Route path="settings" element={<Settings />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
          </Routes>
        </Suspense>
      </BrowserRouter>
      </ToastProvider>
    </QueryClientProvider>
  );
}
