import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Structure Prediction | Bio Nexus',
  description: 'Sequence-to-structure prediction with confidence-aware output.',
  openGraph: { title: 'Structure Prediction | Bio Nexus', description: 'Sequence-to-structure prediction with confidence-aware output.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
