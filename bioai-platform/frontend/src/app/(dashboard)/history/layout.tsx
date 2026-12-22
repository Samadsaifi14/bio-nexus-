import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'History | Bio Nexus',
  description: 'Your previous BioNexus analyses and results.',
  openGraph: { title: 'History | Bio Nexus', description: 'Your previous BioNexus analyses and results.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
