import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Domains & Families | Bio Nexus',
  description: 'InterPro-backed domain architecture, coordinates and functional evidence.',
  openGraph: { title: 'Domains & Families | Bio Nexus', description: 'InterPro-backed domain architecture, coordinates and functional evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
