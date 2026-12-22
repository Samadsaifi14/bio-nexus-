import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Jobs | Bio Nexus',
  description: 'Track running and completed BioNexus analysis jobs.',
  openGraph: { title: 'Jobs | Bio Nexus', description: 'Track running and completed BioNexus analysis jobs.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
