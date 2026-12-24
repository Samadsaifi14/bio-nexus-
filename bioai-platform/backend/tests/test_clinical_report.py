"""Phase 1 clinical-style somatic report: parser, tier engine, RUO labelling."""
import pytest

from app.science.clinical_report import (
    DEMO_VCF, RUO_BANNER, ClinicalReportError, classify_tier, parse_vcf,
    render_html,
)


def test_parse_demo_vcf_depth_vaf():
    parsed = parse_vcf(DEMO_VCF)
    assert len(parsed["variants"]) == 4
    v = parsed["variants"][0]
    assert v["depth"] == 420 and abs(v["vaf"] - 0.405) < 0.001
    assert v["variant_type"] == "SNV"


def test_parse_ad_fallback_and_percent_af():
    vcf = ("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
           "1\t100\t.\tA\tG\t.\tPASS\t.\tGT:AD\t0/1:70,30\n"
           "1\t200\t.\tA\tG\t.\tPASS\tAF=25\tGT\t0/1\n")
    vs = parse_vcf(vcf)["variants"]
    assert vs[0]["vaf"] == 0.3 and vs[0]["depth"] == 100
    assert vs[1]["vaf"] == 0.25


def test_parse_rejects_empty_and_oversized():
    with pytest.raises(ClinicalReportError):
        parse_vcf("##fileformat=VCFv4.2\n")
    big = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n" + "".join(
        f"1\t{i}\t.\tA\tG\t.\tPASS\t.\n" for i in range(1, 2100))
    with pytest.raises(ClinicalReportError):
        parse_vcf(big)


def _v(**kw):
    base = {"chrom": "12", "pos": 1, "ref": "C", "alt": "T", "filter": "PASS",
            "depth": 500, "vaf": 0.4, "vep": {}, "civic": {"evidence": []}}
    base.update(kw)
    return base


def test_tier1_civic_ab_same_tumour():
    v = _v(civic={"evidence": [{"level": "A", "type": "PREDICTIVE",
                                 "disease": "Pancreatic Cancer", "disease_match": True,
                                 "therapies": ["x"], "significance": "SENSITIVITYRESPONSE"}]})
    out = classify_tier(v)
    assert out["tier"] == "I" and "Tier I" in out["rules"][0]


def test_tier2_other_tumour_and_tier3_vus_and_tier4_common():
    v = _v(civic={"evidence": [{"level": "B", "type": "PREDICTIVE",
                                 "disease": "Lung Cancer", "disease_match": False,
                                 "therapies": [], "significance": "RESISTANCE"}]})
    assert classify_tier(v)["tier"] == "II"
    v = _v(vep={"consequence": "missense_variant"})
    assert classify_tier(v)["tier"] == "III"
    v = _v(vep={"consequence": "missense_variant", "gnomad_af": 0.05})
    assert classify_tier(v)["tier"] == "IV"
    v = _v(vep={"consequence": "synonymous_variant"})
    assert classify_tier(v)["tier"] == "IV"


def test_html_report_ruo_and_no_fabricated_columns():
    v = _v(vep={"gene": "KRAS", "hgvs_c": "c.35G>A", "hgvs_p": "p.Gly12Asp",
                "consequence": "missense_variant"})
    v["classification"] = classify_tier(v)
    r = {"report_id": "BNX-TEST", "report_version": 1, "generated_at_utc": "now",
         "vcf_sha256_prefix": "abc", "sample_label": "demo", "tumour_type": "pancreatic cancer",
         "synthetic_demo": True, "result_banner": "x", "variants": [v],
         "tier_counts": {"I": 0, "II": 0, "III": 1, "IV": 0}, "sources": [],
         "limitations": ["Research use only."], "references": ["ref"]}
    html_doc = render_html(r)
    assert RUO_BANNER in html_doc and "SYNTHETIC DEMO" in html_doc
    assert "NCCN" not in html_doc.split("Therapy evidence")[1].split("</table>")[0] \
        if "Therapy evidence" in html_doc else True
