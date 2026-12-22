import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Sign In',
  description: 'Sign in to BioNexus with Google, or explore the bioinformatics workspace as a guest.',
  openGraph: { title: 'Sign In | Bio Nexus', description: 'Sign in to BioNexus with Google, or explore the bioinformatics workspace as a guest.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
