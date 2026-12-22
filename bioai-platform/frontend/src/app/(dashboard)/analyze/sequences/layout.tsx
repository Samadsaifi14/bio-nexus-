import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Sequence Utilities | Bio Nexus',
  description: 'GC content, reverse complement, translation, molecular weight and restriction sites.',
  openGraph: { title: 'Sequence Utilities | Bio Nexus', description: 'GC content, reverse complement, translation, molecular weight and restriction sites.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
