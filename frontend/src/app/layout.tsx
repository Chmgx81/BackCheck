import type { Metadata } from "next";
import localFont from "next/font/local";
import "./globals.css";

const inter = localFont({
  src: "../../public/fonts/inter-latin.woff2",
  variable: "--font-inter",
  weight: "100 900",
  display: "swap",
});

export const metadata: Metadata = {
  title: "BackCheck — Recovery verification workspace",
  description:
    "Test whether a SQLite backup restores and whether the application can read it.",
  openGraph: {
    title: "BackCheck — Recovery verification workspace",
    description: "Restore a copy, run application checks, and save the evidence.",
    type: "website",
  },
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={inter.variable}>
      <body>{children}</body>
    </html>
  );
}
