import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Settings | Bio Nexus',
  description: 'Manage your BioNexus account, usage and appearance settings.',
  openGraph: { title: 'Settings | Bio Nexus', description: 'Manage your BioNexus account, usage and appearance settings.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
