import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Molecular Docking | Bio Nexus',
  description: 'AutoDock Vina docking with pose, affinity and interaction evidence.',
  openGraph: { title: 'Molecular Docking | Bio Nexus', description: 'AutoDock Vina docking with pose, affinity and interaction evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
