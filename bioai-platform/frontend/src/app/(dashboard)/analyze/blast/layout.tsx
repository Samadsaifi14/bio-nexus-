import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'BLAST Search | Bio Nexus',
  description: 'Similarity search with hit-level scores, identity, coverage, alignments and source evidence.',
  openGraph: { title: 'BLAST Search | Bio Nexus', description: 'Similarity search with hit-level scores, identity, coverage, alignments and source evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
