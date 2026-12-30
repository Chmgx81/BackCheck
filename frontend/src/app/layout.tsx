import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "BACKCHECK — Backup recovery test",
  description:
    "Test whether a SQLite backup restores and whether the application can read it.",
  openGraph: {
    title: "BACKCHECK — Backup recovery test",
    description: "Restore a copy, run application checks, and save the evidence.",
    type: "website",
  },
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
