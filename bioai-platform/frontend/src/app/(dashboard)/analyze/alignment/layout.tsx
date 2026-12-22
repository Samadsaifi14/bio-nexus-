import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Multiple Sequence Alignment | Bio Nexus',
  description: 'Conservation-aware MSA with alignment statistics and exportable aligned sequences.',
  openGraph: { title: 'Multiple Sequence Alignment | Bio Nexus', description: 'Conservation-aware MSA with alignment statistics and exportable aligned sequences.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
