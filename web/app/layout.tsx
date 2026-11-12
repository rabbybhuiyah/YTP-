import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Retail Vision",
  description: "Store analytics from the cameras you already have",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
