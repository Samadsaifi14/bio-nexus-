import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Pocket Analysis | Bio Nexus',
  description: 'fpocket detection or explicitly selected exploratory SASA hints.',
  openGraph: { title: 'Pocket Analysis | Bio Nexus', description: 'fpocket detection or explicitly selected exploratory SASA hints.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
