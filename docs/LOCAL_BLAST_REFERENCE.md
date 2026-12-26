# Local Swiss-Prot BLAST

The production BlastTool and pipeline try local NCBI BLAST+ first only for blastp against swissprot/uniprotkb_swissprot. Other database/program scopes retain their configured providers. Unavailable local tooling returns no local result; it never masquerades as a completed zero-hit search.

The image provisions the complete canonical Swiss-Prot FASTA from the fixed official UniProt origin, checks release metadata before/after download, builds a BLAST index and records SHA-256 for the source and all index files. Query runs verify that index identity and retain the reference manifest, release, native XML, task, E-value threshold, thread count and BLAST version. A short query uses the documented blastp-short task.

Native integration fixtures are explicitly small test databases. A separate full-snapshot job executes the predeclared eight-accession recovery controls through the production tool and retains raw XML and query hashes. These same-reference positive controls establish routing and accession recovery, not novel-protein function or external NCBI service availability.

Primary method documentation:
- https://www.ncbi.nlm.nih.gov/books/NBK569839/
- https://www.ncbi.nlm.nih.gov/books/NBK279684/
- https://www.uniprot.org/help/downloads

ADMET audit conventions now test both chemical acceptors and the separate Lipinski N+O count. Their numeric definitions are not interchangeable. NCBI polling status tests recognise STUCK as a terminal service outcome, not a successful biological search.

NCBI's URL API queues programmatic blastp for hours (RTOE 17,996s reproduced 2026-12-26) while blastn completes in about a minute, which is why production blastp routes local Swiss-Prot first, then EBI, with NCBI as last fallback. The NCBI client polls an accepted RID once a minute for the caller's full budget (up to 900s) instead of abandoning it on a huge RTOE estimate, and reports TIMEOUT with the RID if the search does not complete in budget. Live NCBI audit roundtrips use blastn; blastp completion is proven by the local Swiss-Prot and EBI cases. The full-feature audit names every non-passed case in `::error::` annotations and the step summary, so a red run identifies its failing tests without sign-in.
