import type { Metadata, Viewport } from "next";
import { GeistSans } from "geist/font/sans";
import type { ReactNode } from "react";
import { Shell } from "@/components/Shell";
import "./globals.css";

export const metadata: Metadata = { title: "Yaniv Trade", description: "Automated trading of ten large US stocks", robots: { index: false, follow: false } };
export const viewport: Viewport = { themeColor: [{ media: "(prefers-color-scheme: light)", color: "#ffffff" }, { media: "(prefers-color-scheme: dark)", color: "#191919" }] };

export default function Layout({ children }: { children: ReactNode }) {
  return <html lang="en" className={GeistSans.variable}><body><Shell>{children}</Shell></body></html>;
}
