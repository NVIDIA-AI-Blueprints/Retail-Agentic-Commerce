"use client";

import { useCallback, useState } from "react";
import { Navbar, PanelDivider } from "@/components/layout";
import { AgentPanel } from "@/components/agent";
import type { CheckoutMode } from "@/components/agent/ModeTabSwitcher";
import { BusinessPanel } from "@/components/business";
import { AgentActivityPanel } from "@/components/agent-activity";
import { WebhookToAgentActivityBridge } from "@/components/WebhookToAgentActivityBridge";
import { ACPLogProvider } from "@/hooks/useACPLog";
import { AgentActivityLogProvider } from "@/hooks/useAgentActivityLog";
import { Nebula } from "@/kui-foundations-react-external/nebula";

/**
 * Main page - Three-panel layout with Agent simulator, Merchant view, and Agent Activity
 * Uses CSS custom properties for consistent spacing (see globals.css)
 * Wrapped in ACPLogProvider and AgentActivityLogProvider to share logs between panels
 * Features NVIDIA-style Nebula animated background with gradient overlays
 */
export default function Home() {
  const [mode, setMode] = useState<CheckoutMode>("poppy");
  const [poppyReady, setPoppyReady] = useState(false);
  const markPoppyReady = useCallback(() => setPoppyReady(true), []);
  const protocol = mode === "poppy" ? "ucp" : "acp";

  return (
    <ACPLogProvider>
      <AgentActivityLogProvider>
        <WebhookToAgentActivityBridge />
        <div className="min-h-screen h-screen bg-surface-base relative overflow-hidden">
          {/* Nebula Background */}
          <div
            className="pointer-events-none"
            style={{
              position: "fixed",
              top: 0,
              left: 0,
              right: 0,
              bottom: 0,
              width: "100vw",
              height: "100vh",
              zIndex: 0,
              overflow: "hidden",
            }}
          >
            <div style={{ width: "100%", height: "100%" }}>
              <Nebula variant="ambient" />
            </div>
          </div>

          {/* Top Green Gradient Overlay */}
          <div
            className="pointer-events-none"
            style={{
              position: "fixed",
              top: 0,
              left: 0,
              right: 0,
              height: "500px",
              background: "linear-gradient(80.22deg, #BFF230 1.49%, #7CD7FE 99.95%)",
              opacity: 0.12,
              zIndex: 0,
              maskImage:
                "radial-gradient(ellipse 150% 120% at top, black 0%, black 30%, transparent 70%)",
              WebkitMaskImage:
                "radial-gradient(ellipse 150% 120% at top, black 0%, black 30%, transparent 70%)",
            }}
          />

          {/* Bottom Green Gradient Overlay */}
          <div
            className="pointer-events-none"
            style={{
              position: "fixed",
              bottom: 0,
              left: 0,
              right: 0,
              height: "300px",
              background: "linear-gradient(80.22deg, #BFF230 1.49%, #7CD7FE 99.95%)",
              opacity: 0.12,
              zIndex: 0,
              maskImage:
                "radial-gradient(ellipse 120% 130% at bottom, black 0%, black 25%, transparent 60%)",
              WebkitMaskImage:
                "radial-gradient(ellipse 120% 130% at bottom, black 0%, black 25%, transparent 60%)",
            }}
          />

          {/* Content Layer */}
          <div className="relative flex flex-col h-full" style={{ zIndex: 1 }}>
            <Navbar />
            {/* Outer container with generous gutters for premium feel */}
            <div className="commerce-panel-layout flex min-h-0 flex-1 flex-col">
              <main className="flex min-h-0 w-full flex-1 flex-col items-stretch gap-6 xl:h-full xl:flex-row xl:gap-8">
                <h1 className="sr-only">Agentic Commerce Simulator</h1>
                {/* Agent Panel Container */}
                <div className="flex h-[min(80svh,48rem)] min-h-[28rem] min-w-0 shrink-0 xl:h-auto xl:min-h-0 xl:flex-1">
                  <AgentPanel
                    protocol={protocol}
                    activeMode={mode}
                    onModeChange={setMode}
                    onPoppySessionReady={markPoppyReady}
                  />
                </div>

                <div className="hidden xl:contents">
                  <PanelDivider />
                </div>

                {/* Merchant Panel Container */}
                <div className="flex h-[28rem] min-w-0 shrink-0 xl:h-auto xl:flex-1">
                  <BusinessPanel
                    protocol={mode === "native" ? null : protocol}
                    defaultTab={mode === "poppy" ? "pap" : "acp"}
                  />
                </div>

                {/* Agent Activity Panel Container - no divider, same visual group as Merchant */}
                <div className="flex h-[28rem] min-w-0 shrink-0 xl:h-auto xl:flex-1">
                  <AgentActivityPanel showPoppy={mode === "poppy"} poppyReady={poppyReady} />
                </div>
              </main>
            </div>
          </div>
        </div>
      </AgentActivityLogProvider>
    </ACPLogProvider>
  );
}
