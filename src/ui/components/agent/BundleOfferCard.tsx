"use client";

import Image from "next/image";
import { Tag } from "@/components/icons";
import { formatCurrency } from "@/lib/utils";
import type { Product } from "@/types";
import { getProductImage } from "./ProductCard";

/** The retailer's price for the item that pairs with the shopper's choice. */
export interface PoppyBundle {
  product_id: string;
  paired_id: string;
  bundle_price: number;
  discount_percent: number;
  loyalty_points: number;
}

interface BundleOfferCardProps {
  merchant: string;
  product: Product;
  pair: Product;
  bundle: PoppyBundle;
  pending: boolean;
  onAddBoth: () => void;
  onChooseOne: () => void;
}

function BundleItem({
  product,
  price,
  listPrice,
}: {
  product: Product;
  price: number;
  listPrice?: number;
}) {
  return (
    <li className="flex items-center gap-3">
      <span className="relative size-12 shrink-0 overflow-hidden rounded-md">
        <Image
          src={getProductImage(product.id)}
          alt=""
          fill
          sizes="48px"
          className="object-cover"
        />
      </span>
      <span className="min-w-0 flex-1 text-sm text-white">{product.name}</span>
      <span className="text-sm text-white">
        {listPrice !== undefined && (
          <s className="mr-1.5 text-white/60">{formatCurrency(listPrice)}</s>
        )}
        {formatCurrency(price)}
      </span>
    </li>
  );
}

export function BundleOfferCard({
  merchant,
  product,
  pair,
  bundle,
  pending,
  onAddBoth,
  onChooseOne,
}: BundleOfferCardProps) {
  const points = bundle.loyalty_points;
  return (
    <section aria-label={`${merchant} bundle offer`} className="poppy-chat-card">
      <header className="poppy-chat-card-header">
        <Tag className="size-4 shrink-0 text-[#b6ec81]" aria-hidden="true" />
        <span>{merchant}</span>
      </header>
      <div className="poppy-chat-card-body">
        <h3 className="font-semibold text-white">Bundle offer</h3>
        <ul className="grid gap-2">
          <BundleItem product={product} price={product.memberPrice ?? product.basePrice} />
          <BundleItem product={pair} price={bundle.bundle_price} listPrice={pair.basePrice} />
        </ul>
        <p className="text-sm text-[#c0e99b]">
          {bundle.discount_percent}% off the {pair.name}
          {points > 0 && `, with ${points.toLocaleString("en-US")} of your loyalty points applied`}
        </p>
        <div className="poppy-chat-actions">
          <button
            type="button"
            className="nv-button nv-button--primary nv-button--brand text-sm font-semibold disabled:opacity-50"
            onClick={onAddBoth}
            disabled={pending}
          >
            Add both
          </button>
          <button
            type="button"
            className="poppy-chat-secondary-button"
            onClick={onChooseOne}
            disabled={pending}
          >
            Just the {product.name}
          </button>
        </div>
      </div>
    </section>
  );
}
