import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Pairwise Alignment | Bio Nexus',
  description: 'Global or local two-sequence alignment with scoring and complete match/mismatch/gap views.',
  openGraph: { title: 'Pairwise Alignment | Bio Nexus', description: 'Global or local two-sequence alignment with scoring and complete match/mismatch/gap views.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
