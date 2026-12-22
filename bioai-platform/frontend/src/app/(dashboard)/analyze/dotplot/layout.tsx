import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Dot Plot | Bio Nexus',
  description: 'Pairwise/self similarity visualization with tunable window and stringency.',
  openGraph: { title: 'Dot Plot | Bio Nexus', description: 'Pairwise/self similarity visualization with tunable window and stringency.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
