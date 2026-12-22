import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'UniProt Evidence | Bio Nexus',
  description: 'Curated protein annotations, identifiers and functional evidence.',
  openGraph: { title: 'UniProt Evidence | Bio Nexus', description: 'Curated protein annotations, identifiers and functional evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
