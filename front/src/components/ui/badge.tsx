import { cva, type VariantProps } from "class-variance-authority";
import type { HTMLAttributes } from "react";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset",
  {
    variants: {
      variant: {
        default: "bg-brand-50 text-brand-700 ring-brand-200",
        neutral: "bg-slate-100 text-slate-700 ring-slate-200",
        success: "bg-success-50 text-success-700 ring-success-500/20",
        warning: "bg-warning-50 text-warning-700 ring-warning-500/20",
        danger: "bg-danger-50 text-danger-700 ring-danger-500/20",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
);

export interface BadgeProps
  extends HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant, className }))} {...props} />;
}
