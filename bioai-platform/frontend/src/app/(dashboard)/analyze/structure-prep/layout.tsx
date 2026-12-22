import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Structure Preparation | Bio Nexus',
  description: 'Broken-chain detection, repair, cleanup and pocket preparation workflow.',
  openGraph: { title: 'Structure Preparation | Bio Nexus', description: 'Broken-chain detection, repair, cleanup and pocket preparation workflow.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
