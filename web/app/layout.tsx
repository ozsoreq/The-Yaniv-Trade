import type { Metadata, Viewport } from "next";
import { GeistSans } from "geist/font/sans";
import { connection } from "next/server";
import type { ReactNode } from "react";
import { Shell } from "@/components/Shell";
import "./globals.css";

export const metadata: Metadata = { title: "Yaniv Trade", description: "Automated trading of ten large US stocks", robots: { index: false, follow: false } };
export const viewport: Viewport = { themeColor: [{ media: "(prefers-color-scheme: light)", color: "#f4f6f9" }, { media: "(prefers-color-scheme: dark)", color: "#0c0e13" }] };

export default async function Layout({ children }: { children: ReactNode }) {
  await connection(); // built for each request, so that the scripts carry that request's number (proxy.ts)
  return <html lang="en" className={GeistSans.variable}><body><Shell>{children}</Shell></body></html>;
}
