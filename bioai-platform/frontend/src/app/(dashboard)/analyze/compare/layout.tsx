import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Structure Compare | Bio Nexus',
  description: 'Structural similarity and comparative geometry.',
  openGraph: { title: 'Structure Compare | Bio Nexus', description: 'Structural similarity and comparative geometry.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
