import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Motif Scanner | Bio Nexus',
  description: 'PROSITE/custom motif scanning with residue coordinates and match evidence.',
  openGraph: { title: 'Motif Scanner | Bio Nexus', description: 'PROSITE/custom motif scanning with residue coordinates and match evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
