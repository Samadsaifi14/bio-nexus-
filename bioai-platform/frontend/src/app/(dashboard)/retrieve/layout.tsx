import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Retrieve | Bio Nexus',
  description: 'Retrieve sequences and records from public biological databases.',
  openGraph: { title: 'Retrieve | Bio Nexus', description: 'Retrieve sequences and records from public biological databases.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
