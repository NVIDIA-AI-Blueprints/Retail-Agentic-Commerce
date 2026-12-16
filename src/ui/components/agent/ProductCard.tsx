"use client";

import Image from "next/image";
import { Text, Stack } from "@kui/foundations-react-external";
import { Check } from "@/components/icons";
import { formatCurrency } from "@/lib/utils";
import type { Product } from "@/types";

/**
 * Get product image URL based on product ID
 * Images are named after product IDs: prod_1.jpeg, prod_2.jpeg, etc.
 */
export function getProductImage(productId: string | undefined): string {
  if (productId && productId.startsWith("prod_")) {
    return `/${productId}.jpeg`;
  }
  // Fallback to first product image
  return "/prod_1.jpeg";
}

interface ProductCardProps {
  product: Product;
  onBuy?: (product: Product) => void;
  /** The shopper picked this product and is waiting for the merchant. */
  selected?: boolean;
}

/**
 * Product card displaying t-shirt details
 * Enhanced with proper surface differentiation, borders, and hover states
 */
export function ProductCard({ product, onBuy, selected = false }: ProductCardProps) {
  const handleClick = () => {
    onBuy?.(product);
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      onBuy?.(product);
    }
  };

  return (
    <article
      className={`group h-fit cursor-pointer bg-[#c8c8d0] rounded-xl overflow-hidden transition-all duration-300 ease-out hover:shadow-2xl hover:-translate-y-2 hover:scale-[1.02] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 focus-visible:ring-offset-[#0f0f0f] ${
        selected ? "ring-4 ring-[#76b900] ring-offset-2 ring-offset-[#0f0f0f]" : ""
      }`}
      onClick={handleClick}
      onKeyDown={handleKeyDown}
      tabIndex={0}
      role="button"
      aria-pressed={selected}
      aria-label={`Select ${product.name} - ${formatCurrency(product.memberPrice ?? product.basePrice)}${product.memberPrice !== undefined ? " member price" : ""}`}
    >
      {/* Product Image */}
      <div className="aspect-square w-full bg-[#c8c8d0] overflow-hidden relative rounded-t-xl">
        <Image
          src={getProductImage(product.id)}
          alt={product.name}
          fill
          sizes="220px"
          className="object-cover transition-transform duration-300 group-hover:scale-110"
          priority
        />
        {selected && (
          <span className="absolute left-2 top-2 flex items-center gap-1 rounded-full bg-[#76b900] px-2 py-0.5 text-xs font-semibold text-black">
            <Check className="size-3" aria-hidden="true" />
            Selected
          </span>
        )}
      </div>

      {/* Product Info */}
      <div
        className="bg-[#e8e8ec] rounded-b-xl transition-colors duration-300 group-hover:bg-[#f0f0f4]"
        style={{ padding: "20px" }}
      >
        <Stack gap="1.5">
          <Text kind="label/semibold/md" className="text-gray-900">
            {product.name}
          </Text>
          {(product.variant || product.size) && (
            <Text kind="body/regular/sm" className="text-gray-600">
              {[product.variant, product.size].filter(Boolean).join(" - ")}
            </Text>
          )}
          <div className="pt-1">
            {product.memberPrice !== undefined ? (
              <>
                <span className="mr-2 text-xs text-gray-600 line-through">
                  {formatCurrency(product.basePrice)}
                </span>
                <Text kind="label/bold/md" className="text-gray-900">
                  {formatCurrency(product.memberPrice)}
                </Text>
                <span className="block text-xs font-semibold text-green-800">Member price</span>
              </>
            ) : (
              <Text kind="label/bold/md" className="text-gray-900">
                {formatCurrency(product.basePrice)}
              </Text>
            )}
          </div>
        </Stack>
      </div>
    </article>
  );
}
