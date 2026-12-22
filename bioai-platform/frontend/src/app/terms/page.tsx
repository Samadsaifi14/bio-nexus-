import type { Metadata } from 'next';
import Link from 'next/link';

export const metadata: Metadata = {
  title: 'Terms of use',
  description: 'Terms for using the BioNexus bioinformatics research workspace.',
};

export default function TermsPage() {
  return (
    <main className="mx-auto max-w-3xl px-5 py-14 leading-relaxed">
      <p><Link href="/" className="underline">← BioNexus</Link></p>
      <h1 className="mt-6 text-3xl font-semibold">Terms of use</h1>
      <p className="mt-2 text-sm opacity-70">Last updated 22 December 2026. Plain-language terms; this is information, not legal advice.</p>

      <h2 className="mt-8 text-xl font-semibold">What BioNexus is</h2>
      <p className="mt-2">BioNexus is a free research and education workspace for bioinformatics analysis (25 analysis methods, including sequence, structure, docking and RNA-seq workflows). It is not a clinical, diagnostic or medical service, and results must not be used for patient care decisions.</p>

      <h2 className="mt-8 text-xl font-semibold">Who may use it</h2>
      <p className="mt-2">BioNexus is intended for users aged 18 or over. If you are under 18, use it only with the consent of a parent or lawful guardian. By signing in or continuing as a guest you confirm that this applies to you.</p>

      <h2 className="mt-8 text-xl font-semibold">Your responsibilities</h2>
      <ul className="mt-2 list-disc space-y-2 pl-6">
        <li>Only submit data you have the right to use. Do not submit personal, patient-identifiable or otherwise sensitive data.</li>
        <li>Check results before relying on them. Methods state their evidence and limits; an AI-written explanation interprets computed results and is not independent validation.</li>
        <li>Do not misuse the service (for example, attempting to access other users&apos; data, or overloading the shared compute).</li>
      </ul>

      <h2 className="mt-8 text-xl font-semibold">No payments or subscriptions</h2>
      <p className="mt-2">BioNexus currently has no paid plans, checkout, subscriptions or auto-renewals. If that ever changes, pricing, cancellation and renewal-notice terms will be published here before any charge.</p>

      <h2 className="mt-8 text-xl font-semibold">Availability and liability</h2>
      <p className="mt-2">BioNexus is provided as-is for research and education, without warranties. The service may be unavailable at times (for example during maintenance or free-tier hosting restarts). To the extent permitted by law, the maintainers are not liable for losses arising from use of, or inability to use, the service or its results.</p>

      <h2 className="mt-8 text-xl font-semibold">Privacy</h2>
      <p className="mt-2">How personal data is handled is described in the <Link href="/privacy" className="underline">privacy notice</Link>.</p>
    </main>
  );
}
