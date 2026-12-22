import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Primer Design | Bio Nexus',
  description: 'Primer3-backed primer design and oligo QC.',
  openGraph: { title: 'Primer Design | Bio Nexus', description: 'Primer3-backed primer design and oligo QC.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
