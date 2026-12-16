"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Check, Tag } from "@/components/icons";
import { useChatThread } from "@/hooks/useChatThread";
import { chatMessage, formatCurrency, jsonLines } from "@/lib/utils";
import type { ChatMessage as Message, Product } from "@/types";
import { BundleOfferCard, type PoppyBundle } from "./BundleOfferCard";
import { ChatComposer } from "./ChatComposer";
import { ChatMessage } from "./ChatMessage";
import { PhoneAppBar } from "./PhoneFrame";
import { ProductGrid } from "./ProductGrid";
import { SuggestedPrompts } from "./SuggestedPrompts";

interface PoppyProduct {
  id: string;
  name: string;
  price: number;
  member_price?: number | null;
  description?: string;
  image_url?: string;
  sku?: string;
  stock_count?: number;
}

interface PoppySession {
  signed_in: boolean;
  /** The retailers Poppy can reach. */
  retailers?: { name: string }[];
  /** The retailer the user chose for this chat, once they named one. */
  merchant_name?: string | null;
  products?: PoppyProduct[];
  operation?: PoppyOperation | null;
  operation_reply?: string | null;
  sign_in_scope?: string | null;
  sign_in_purpose?: string | null;
  resume_failed?: boolean;
}

interface PoppyOperation {
  operation_id: string;
  revision: string;
  summary: string;
  terms: {
    action: "return" | "exchange";
    order_id: string;
    item_name: string;
    quantity: number;
    original_size?: string;
    refund?: { amount: number; currency: string };
    replacement_size?: string | null;
    replacement_sku?: string | null;
    price_difference?: { amount: number; currency: string };
  };
}

interface PoppyTurn extends PoppySession {
  /** Poppy's interpretation of the retailer's reply, written for the user. */
  reply: string;
  products: PoppyProduct[];
  needs_sign_in: boolean;
  bundle?: PoppyBundle | null;
  /** Products the user decided to buy, such as an answer to a bundle offer. */
  checkout?: string[];
}

/**
 * A line of a streamed turn: Poppy's note to the user, sent before it contacts the
 * retailer, then the reply, or an error.
 */
type TurnStep = { ack: string } | PoppyTurn | { error: string };

type Pending = "message" | "merchant" | "choice" | "approval" | "consent" | "reset";

const STATUS: Record<Pending, string> = {
  message: "Poppy is thinking…",
  merchant: "Waiting for the merchant…",
  choice: "Waiting for the merchant…",
  approval: "Waiting for the merchant…",
  consent: "Waiting for the merchant…",
  reset: "Resetting chat…",
};

interface BundleOffer {
  bundle: PoppyBundle;
  product: Product;
  pair: Product;
}

const ORDER_SCOPE = "poppy:orders:manage";
const NO_RETAILER = "the retailer";
const RESUME_FAILED =
  "Your account is connected, but the retailer didn’t respond. Send your request again.";

/**
 * Sample requests, each naming a store from Poppy's directory, because Poppy only
 * contacts a retailer the user names.
 */
function samplePrompts(retailers: { name: string }[]): string[] {
  const store = retailers[0]?.name;
  if (!store) return [];
  return [
    `Find a lightweight tee under $35 at ${store} and check my member price`,
    `Return the Classic Tee from my ${store} order`,
    `Exchange my ${store} V-Neck Tee for a medium`,
  ];
}

const GREETING = "Hi! I'm Poppy, your shopping agent. Try one of these:";

function toProduct(product: PoppyProduct, signedIn: boolean): Product {
  return {
    id: product.id,
    sku: product.sku ?? product.id,
    name: product.name,
    description: product.description ?? "",
    basePrice: product.price,
    ...(signedIn && typeof product.member_price === "number" && product.member_price < product.price
      ? { memberPrice: product.member_price }
      : {}),
    stockCount: product.stock_count ?? 0,
    minMargin: 0,
    imageUrl: product.image_url ?? "",
  };
}

function OperationCard({
  merchant,
  operation,
  pending,
  retry,
  onApprove,
  onDismiss,
}: {
  merchant: string;
  operation: PoppyOperation;
  pending: boolean;
  retry: boolean;
  onApprove: () => void;
  onDismiss: () => void;
}) {
  const terms = operation.terms;
  return (
    <section aria-label={`${merchant} ${terms.action} proposal`} className="poppy-chat-card">
      <header className="poppy-chat-card-header">
        <Tag className="size-4 shrink-0 text-[#b6ec81]" aria-hidden="true" />
        <span>{merchant}</span>
      </header>
      <div className="poppy-chat-card-body">
        <h3 className="font-semibold text-white">Review {terms.action}</h3>
        <p className="text-sm text-white/85">{operation.summary}</p>
        <dl className="poppy-chat-terms text-sm">
          <dt className="text-white/75">Order</dt>
          <dd className="break-all">{terms.order_id}</dd>
          <dt className="text-white/75">Item</dt>
          <dd>
            {terms.quantity} × {terms.item_name}
            {terms.original_size ? ` (${terms.original_size})` : ""}
          </dd>
          {terms.replacement_size && (
            <>
              <dt className="text-white/75">Replacement size</dt>
              <dd>
                {terms.replacement_size}
                {terms.replacement_sku ? ` (${terms.replacement_sku})` : ""}
              </dd>
            </>
          )}
          {terms.refund && (
            <>
              <dt className="text-white/75">Refund</dt>
              <dd>{formatCurrency(terms.refund.amount, terms.refund.currency)}</dd>
            </>
          )}
          {terms.price_difference && (
            <>
              <dt className="text-white/75">Price difference</dt>
              <dd>
                {formatCurrency(terms.price_difference.amount, terms.price_difference.currency)}
              </dd>
            </>
          )}
        </dl>
        <div className="poppy-chat-actions">
          <button
            type="button"
            className="nv-button nv-button--primary nv-button--brand text-sm font-semibold disabled:opacity-50"
            onClick={onApprove}
            disabled={pending}
          >
            {retry ? "Retry approval" : `Approve ${terms.action}`}
          </button>
          {!retry && (
            <button
              type="button"
              className="poppy-chat-secondary-button"
              onClick={onDismiss}
              disabled={pending}
            >
              Not now
            </button>
          )}
        </div>
      </div>
    </section>
  );
}

interface PoppyChatProps {
  onSelect: (product: Product, addOns?: Product[]) => void;
  onReset?: () => void;
  onSessionReady?: () => void;
}

export function PoppyChat({ onSelect, onReset, onSessionReady }: PoppyChatProps) {
  const { messages, setMessages, draft, setDraft, send: sendMessage } = useChatThread();
  const [products, setProducts] = useState<Product[]>([]);
  const [loadingSession, setLoadingSession] = useState(true);
  const [pending, setPending] = useState<Pending | null>(null);
  const [challenge, setChallenge] = useState<{
    scope: string | null;
    purpose: string | null;
  } | null>(null);
  const [operation, setOperation] = useState<PoppyOperation | null>(null);
  const [offer, setOffer] = useState<BundleOffer | null>(null);
  const [chosen, setChosen] = useState<Product | null>(null);
  const [retryApproval, setRetryApproval] = useState(false);
  const [signedIn, setSignedIn] = useState(false);
  const [merchant, setMerchant] = useState(NO_RETAILER);
  const [retailers, setRetailers] = useState<{ name: string }[]>([]);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const conversation = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const busy = pending !== null;
  const prompts = samplePrompts(retailers);
  const orderAccess = challenge?.scope === ORDER_SCOPE;
  const status =
    pending === "choice" && chosen
      ? `Asking ${merchant} about the ${chosen.name}…`
      : pending && STATUS[pending];

  /** Applies what the merchant session says: account, products, pending terms. */
  const applySession = useCallback(
    (session: PoppySession) => {
      setSignedIn(session.signed_in);
      if (session.merchant_name) setMerchant(session.merchant_name);
      setProducts((session.products ?? []).map((product) => toProduct(product, session.signed_in)));
      setOperation(session.operation ?? null);
      const reply = session.operation_reply;
      if (reply) setMessages((current) => [...current, chatMessage("agent", reply)]);
      if (session.resume_failed) setError(RESUME_FAILED);
    },
    [setMessages]
  );

  useEffect(() => {
    const controller = new AbortController();
    async function loadSession() {
      try {
        const response = await fetch("/api/poppy/session", { signal: controller.signal });
        if (!response.ok) throw new Error("Could not load the shopping session");
        const session = (await response.json()) as PoppySession;
        if (controller.signal.aborted) return;

        applySession(session);
        setRetailers(session.retailers ?? []);
        onSessionReady?.();
      } catch {
        if (!controller.signal.aborted) {
          setError("The shopping session couldn’t load. Try resetting the chat.");
        }
      } finally {
        if (!controller.signal.aborted) setLoadingSession(false);
      }
    }

    void loadSession();
    return () => controller.abort();
  }, [applySession, onSessionReady]);

  useEffect(() => {
    if (conversation.current) conversation.current.scrollTop = conversation.current.scrollHeight;
  }, [messages, products, challenge, operation, offer, pending, notice, error]);

  function showReply(turn: PoppyTurn) {
    setMessages((current) => [...current, chatMessage("agent", turn.reply)]);
    const products = turn.products.map((product) => toProduct(product, turn.signed_in));
    const bundle = turn.bundle;
    const chosen = bundle && products.find((product) => product.id === bundle.product_id);
    const pair = bundle && products.find((product) => product.id === bundle.paired_id);
    setOffer(bundle && chosen && pair ? { bundle, product: chosen, pair } : null);
    const [buy, ...addOns] = (turn.checkout ?? []).flatMap((id) =>
      products.filter((product) => product.id === id)
    );
    // A bundle offer shows its products on the offer card, and checkout in its own window.
    setProducts(bundle || buy ? [] : products);
    setSignedIn(turn.signed_in);
    if (turn.merchant_name) setMerchant(turn.merchant_name);
    setChallenge(
      turn.needs_sign_in
        ? { scope: turn.sign_in_scope ?? null, purpose: turn.sign_in_purpose ?? null }
        : null
    );
    setOperation(turn.operation ?? null);
    if (buy) onSelect(buy, addOns);
  }

  async function send(message: string) {
    const trimmed = message.trim();
    if (!trimmed || busy || retryApproval || loadingSession) return;
    setPending("message");
    setError("");
    setNotice("");
    const delivered = await sendMessage(trimmed, async (text) => {
      const response = await fetch("/api/poppy/turn", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/x-ndjson" },
        body: JSON.stringify({ message: text }),
      });
      if (!response.ok || !response.body) throw new Error("Poppy turn failed");
      let note: Message | null = null;
      try {
        for await (const step of jsonLines<TurnStep>(response.body)) {
          if ("error" in step) throw new Error(step.error);
          if ("reply" in step) {
            showReply(step);
            return;
          }
          const sent = chatMessage("agent", step.ack);
          note = sent;
          setMessages((current) => [...current, sent]);
          setPending("merchant");
        }
        throw new Error("Poppy turn ended without a reply");
      } catch (error) {
        // A failed turn is withdrawn with the user's message, so a resend starts clean.
        const withdrawn = note?.id;
        setMessages((current) => current.filter((message) => message.id !== withdrawn));
        throw error;
      }
    });
    if (!delivered) {
      setError("The shopping agent couldn’t respond. Try sending your message again.");
    }
    setPending(null);
  }

  /** Tells the retailer which product the user chose, which may bring a bundle offer. */
  async function choose(product: Product) {
    if (busy || retryApproval) return;
    setPending("choice");
    setChosen(product);
    setError("");
    setNotice("");
    try {
      const response = await fetch("/api/poppy/choose", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ product_id: product.id }),
      });
      if (!response.ok) throw new Error("Poppy choice failed");
      const turn = (await response.json()) as PoppyTurn;
      showReply(turn);
      if (!turn.bundle) onSelect(product);
    } catch {
      // The offer is optional: the user still checks out with their choice.
      onSelect(product);
    } finally {
      setPending(null);
      setChosen(null);
    }
  }

  async function connectAccount() {
    if (!challenge || busy) return;
    setPending("consent");
    setError("");
    setNotice("");
    try {
      const response = await fetch("/api/poppy/consent", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(challenge.scope ? { scope: challenge.scope } : {}),
      });
      if (!response.ok) throw new Error("Poppy consent failed");
      const session = (await response.json()) as PoppySession;
      applySession(session);
      setChallenge(null);
      setNotice(`Account connected to ${session.merchant_name ?? merchant}.`);
    } catch {
      setError("Sign-in couldn’t complete. Try connecting your account again.");
    } finally {
      setPending(null);
    }
  }

  async function resetChat() {
    if (busy || loadingSession) return;
    setPending("reset");
    setError("");
    try {
      const response = await fetch("/api/poppy/reset", { method: "POST" });
      if (!response.ok) throw new Error("Poppy reset failed");
      const session = (await response.json()) as PoppySession;
      setSignedIn(session.signed_in);
      setMerchant(NO_RETAILER);
      setRetailers(session.retailers ?? []);
      setMessages([]);
      setDraft("");
      setProducts([]);
      setChallenge(null);
      setOperation(null);
      setOffer(null);
      setRetryApproval(false);
      setNotice("");
      onSessionReady?.();
      onReset?.();
    } catch {
      setError("The chat couldn’t reset. Try again.");
    } finally {
      setPending(null);
    }
  }

  async function approve() {
    if (!operation || !signedIn || busy) return;
    setPending("approval");
    setError("");
    setNotice("");
    try {
      const response = await fetch("/api/poppy/approval", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          operation_id: operation.operation_id,
          revision: operation.revision,
        }),
      });
      if (response.status >= 500) throw new Error("Approval outcome unavailable");
      setRetryApproval(false);
      if (!response.ok) {
        setOperation(null);
        setError("The merchant rejected this approval. Ask Poppy for current terms.");
        return;
      }
      showReply((await response.json()) as PoppyTurn);
    } catch {
      setRetryApproval(true);
      setError("We couldn’t confirm the outcome. Retry this approval to check its status.");
    } finally {
      setPending(null);
    }
  }

  return (
    <>
      <h2 className="sr-only">Personal Agent Protocol</h2>
      <PhoneAppBar title="Poppy" subtitle="Your shopping agent">
        {!loadingSession && signedIn && (
          <span className="poppy-chat-account">
            <Check className="size-3 text-[#a8df66]" aria-hidden="true" />
            Account connected
          </span>
        )}
        <button
          type="button"
          className="poppy-chat-secondary-button"
          onClick={() => void resetChat()}
          disabled={busy || loadingSession}
        >
          Reset chat
        </button>
      </PhoneAppBar>
      <div ref={conversation} className="glass-content poppy-chat-content min-h-0 flex-1">
        {messages.length === 0 && (
          <SuggestedPrompts
            prompts={prompts}
            greeting={GREETING}
            onPick={(text) => void send(text)}
            disabled={loadingSession || busy || retryApproval}
          />
        )}
        <div role="log" aria-label="Poppy conversation" className="poppy-chat-messages">
          {messages.map((message) => (
            <ChatMessage key={message.id} message={message} />
          ))}
        </div>
        {challenge && (
          <section aria-label={`${merchant} sign-in`} className="poppy-sign-in">
            <header className="poppy-sign-in-brand">
              <span className="poppy-sign-in-mark" aria-hidden="true">
                {merchant.charAt(0).toUpperCase()}
              </span>
              <h3 className="poppy-sign-in-title">Sign in to {merchant}</h3>
            </header>
            {challenge.purpose && (
              <div className="poppy-sign-in-scope">
                <p className="poppy-sign-in-label">Poppy is asking for access to</p>
                <p className="poppy-sign-in-permission">
                  <Check className="size-4 shrink-0" aria-hidden="true" />
                  <span>{challenge.purpose}</span>
                </p>
              </div>
            )}
            <div className="poppy-sign-in-account">
              <span className="poppy-sign-in-avatar" aria-hidden="true">
                DM
              </span>
              <span>
                <span className="poppy-sign-in-account-name">Demo member</span>
                <span className="poppy-sign-in-account-detail">
                  Demo account · No credentials needed
                </span>
              </span>
            </div>
            <button
              type="button"
              className="poppy-sign-in-primary"
              onClick={() => void connectAccount()}
              disabled={busy}
            >
              Sign in with demo account
            </button>
            <button
              type="button"
              className="poppy-sign-in-secondary"
              onClick={() => {
                setChallenge(null);
                setNotice(
                  orderAccess
                    ? "Order access was skipped."
                    : signedIn
                      ? "Member pricing access was skipped."
                      : "You’re shopping as a guest."
                );
                input.current?.focus();
              }}
              disabled={busy}
            >
              {orderAccess || signedIn ? "Not now" : "Continue as guest"}
            </button>
          </section>
        )}
        {operation && signedIn && (
          <OperationCard
            merchant={merchant}
            operation={operation}
            pending={busy}
            retry={retryApproval}
            onApprove={() => void approve()}
            onDismiss={() => {
              setOperation(null);
              setNotice("Approval dismissed.");
              input.current?.focus();
            }}
          />
        )}
        {offer && (
          <BundleOfferCard
            merchant={merchant}
            product={offer.product}
            pair={offer.pair}
            bundle={offer.bundle}
            pending={busy}
            onAddBoth={() => onSelect(offer.product, [offer.pair])}
            onChooseOne={() => onSelect(offer.product)}
          />
        )}
        {products.length > 0 && (
          <ProductGrid
            products={products}
            onSelect={(product) => void choose(product)}
            selectedId={chosen?.id ?? null}
          />
        )}
        <p role="status" className={busy ? "text-sm text-white/65" : "text-sm text-[#c0e99b]"}>
          {status || notice}
        </p>
        {error && (
          <p role="alert" className="text-sm text-red-300">
            {error}
          </p>
        )}
      </div>
      <div className="chat-composer">
        <ChatComposer
          ref={input}
          label="Message Poppy"
          placeholder="Message Poppy"
          value={draft}
          onChange={setDraft}
          onSend={(text) => void send(text)}
          disabled={loadingSession || busy || retryApproval}
          inputDisabled={pending === "reset"}
        />
      </div>
    </>
  );
}
