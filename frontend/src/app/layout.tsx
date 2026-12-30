import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "BACKCHECK — Recovery verification workspace",
  description:
    "Test whether a SQLite backup restores and whether the application can read it.",
  openGraph: {
    title: "BACKCHECK — Recovery verification workspace",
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
