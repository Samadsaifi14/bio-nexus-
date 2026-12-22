import type { Metadata } from 'next';
import Link from 'next/link';

export const metadata: Metadata = {
  title: 'Privacy notice',
  description: 'What personal data BioNexus collects, why, how long it is kept, and how to contact us about it.',
};

export default function PrivacyPage() {
  return (
    <main className="mx-auto max-w-3xl px-5 py-14 leading-relaxed">
      <p><Link href="/" className="underline">← BioNexus</Link></p>
      <h1 className="mt-6 text-3xl font-semibold">Privacy notice</h1>
      <p className="mt-2 text-sm opacity-70">Last updated 22 December 2026. Plain-language summary of how BioNexus handles personal data, written with India&apos;s Digital Personal Data Protection Act, 2023 (DPDP Act) in mind. This is information, not legal advice.</p>

      <h2 className="mt-8 text-xl font-semibold">Who runs BioNexus</h2>
      <p className="mt-2">BioNexus is a research and education bioinformatics workspace built at Jamia Millia Islamia. It is free to use; there are no paid plans, subscriptions or payments.</p>

      <h2 className="mt-8 text-xl font-semibold">What we collect and why</h2>
      <ul className="mt-2 list-disc space-y-2 pl-6">
        <li><strong>Account data (only if you sign in with Google):</strong> your name, email address and profile picture as provided by Google, used to identify your workspace and keep your job history together.</li>
        <li><strong>Guest sessions:</strong> if you continue as a guest, an anonymous session identifier is created so your runs can be stored. Guest results are kept for 24 hours.</li>
        <li><strong>Analysis inputs and results:</strong> sequences, count matrices, structures and other data you submit, plus the results produced, stored so you can view, download and share them. Do not submit personal or patient-identifiable data; BioNexus is a research tool, not a clinical or diagnostic service.</li>
        <li><strong>Error reports:</strong> if the app crashes, a technical error report (error message, browser and page) may be sent to our error-monitoring provider (Sentry) so we can fix bugs. We do not use session replay, keystroke recording, advertising trackers or behavioural analytics.</li>
        <li><strong>API keys:</strong> if you create a BioNexus API key, a hashed record is stored so the key can be recognised.</li>
      </ul>

      <h2 className="mt-8 text-xl font-semibold">Children&apos;s data</h2>
      <p className="mt-2">Under the DPDP Act, a child is a person under 18. BioNexus is intended for students and researchers aged 18 or over. If you are under 18, please use BioNexus only with the consent of a parent or lawful guardian, and do not create an account without that consent. We do not knowingly collect children&apos;s personal data for tracking, behavioural monitoring or targeted advertising, and we do not run advertising at all. If you believe a child&apos;s data has been provided without guardian consent, contact us and we will delete it.</p>

      <h2 className="mt-8 text-xl font-semibold">How long we keep data</h2>
      <ul className="mt-2 list-disc space-y-2 pl-6">
        <li>Guest results: 24 hours.</li>
        <li>Signed-in job history and results: kept while your account exists, so you can revisit your work. You can ask us to delete your account and its data.</li>
        <li>Error reports: retained by the monitoring provider for a limited period for debugging.</li>
      </ul>

      <h2 className="mt-8 text-xl font-semibold">Sharing</h2>
      <p className="mt-2">We do not sell personal data. Data is processed by the infrastructure providers that run BioNexus (hosting, database/authentication and error monitoring) only to operate the service. Analysis inputs may be sent to public scientific services (for example NCBI, EBI or UniProt) when a method requires it; those services receive the scientific input, not your account identity. Results are shared with other people only when you use a share link.</p>

      <h2 className="mt-8 text-xl font-semibold">Security</h2>
      <p className="mt-2">Access to stored jobs and results is restricted per user by database row-level security. Secret/service keys are kept on the server only and are never shipped in the web app. No system is perfectly secure; please do not upload sensitive personal data.</p>

      <h2 className="mt-8 text-xl font-semibold">Your rights and grievances</h2>
      <p className="mt-2">You may ask what personal data we hold about you, ask for correction or deletion, and withdraw consent for account-based processing by asking us to delete your account. For any privacy question or grievance, contact: <strong>[grievance contact email to be added by the BioNexus maintainer]</strong>. We will respond and, if we cannot resolve a grievance, you may approach the Data Protection Board of India once it is operational under the DPDP Act.</p>

      <h2 className="mt-8 text-xl font-semibold">Changes</h2>
      <p className="mt-2">If this notice changes materially, the updated version will be posted here with a new date.</p>

      <p className="mt-10 text-sm"><Link href="/terms" className="underline">Terms of use</Link></p>
    </main>
  );
}
