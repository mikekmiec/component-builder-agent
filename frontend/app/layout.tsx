import type { Metadata } from "next";

import "./globals.css";

export const metadata: Metadata = {
  title: "Component Builder",
  description: "An agentic web component builder: streaming, tool-using, checked, and confirm-before-export.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
