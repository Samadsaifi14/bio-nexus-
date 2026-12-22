import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'SWISS-MODEL | Bio Nexus',
  description: 'Homology-model and experimental-structure retrieval.',
  openGraph: { title: 'SWISS-MODEL | Bio Nexus', description: 'Homology-model and experimental-structure retrieval.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
