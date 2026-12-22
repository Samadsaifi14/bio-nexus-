import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Molecular Dynamics | Bio Nexus',
  description: 'Molecular dynamics simulation with trajectory quality checks.',
  openGraph: { title: 'Molecular Dynamics | Bio Nexus', description: 'Molecular dynamics simulation with trajectory quality checks.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
