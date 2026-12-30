import type { Metadata } from "next";
import StyledComponentsRegistry from "@/lib/StyledComponentsRegistry";
import "./globals.css";

export const metadata: Metadata = {
  title: "BACKCHECK — Prove your recovery works",
  description:
    "Restore database backups in isolated environments and verify real application recovery.",
  openGraph: {
    title: "BACKCHECK — Prove your recovery works",
    description:
      "Don't trust your backup status. Prove that you can recover.",
    type: "website",
  },
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <StyledComponentsRegistry>{children}</StyledComponentsRegistry>
      </body>
    </html>
  );
}
