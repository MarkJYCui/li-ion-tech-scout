"""
Unit tests for `chem_format.py` — presentation-layer Unicode chemical formula,
ion, and electrochemistry unit subscript/superscript formatter.
"""

from __future__ import annotations

import pandas as pd
import pytest

from chem_format import (
    format_chem_dataframe,
    format_chem_optional,
    format_chem_text,
    format_chem_value,
)


class TestChemicalFormulaFormatting:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("LiFePO4", "LiFePO₄"),
            ("Li(Ni0.6Co0.2Mn0.2)O2", "Li(Ni₀.₆Co₀.₂Mn₀.₂)O₂"),
            ("LiNi0.8Mn0.1Co0.1O2", "LiNi₀.₈Mn₀.₁Co₀.₁O₂"),
            ("LiNi0.83Co0.11Mn0.06O2", "LiNi₀.₈₃Co₀.₁₁Mn₀.₀₆O₂"),
            ("LiNi0.33Mn0.33Co0.33O2", "LiNi₀.₃₃Mn₀.₃₃Co₀.₃₃O₂"),
            ("Li6PS5Cl", "Li₆PS₅Cl"),
            ("Li5.5PS4.5Cl1.5", "Li₅.₅PS₄.₅Cl₁.₅"),
            ("Li10GeP2S12", "Li₁₀GeP₂S₁₂"),
            ("Li3PS4", "Li₃PS₄"),
            ("γ-Li3PS4", "γ-Li₃PS₄"),
            ("Li2ZrCl6", "Li₂ZrCl₆"),
            ("Li3InCl6", "Li₃InCl₆"),
            ("Li7La3Zr2O12", "Li₇La₃Zr₂O₁₂"),
            ("Li6.4La3Zr1.4Ta0.6O12", "Li₆.₄La₃Zr₁.₄Ta₀.₆O₁₂"),
            ("Li1.3Al0.3Ti1.7(PO4)3", "Li₁.₃Al₀.₃Ti₁.₇(PO₄)₃"),
            ("Li4Ti5O12", "Li₄Ti₅O₁₂"),
            ("LiCoO2", "LiCoO₂"),
            ("LiNiO2", "LiNiO₂"),
            ("LiPF6", "LiPF₆"),
            ("LiBF4", "LiBF₄"),
            ("LiClO4", "LiClO₄"),
            ("LiNO3", "LiNO₃"),
            ("Li2CO3", "Li₂CO₃"),
            ("Li2S", "Li₂S"),
            ("Ag2S", "Ag₂S"),
            ("AgNO3", "AgNO₃"),
            ("Mg16Bi84", "Mg₁₆Bi₈₄"),
            ("Li3Bi", "Li₃Bi"),
            ("Li9Al4", "Li₉Al₄"),
            ("BaTiO3-Li0.33La0.56TiO3-x", "BaTiO₃-Li₀.₃₃La₀.₅₆TiO₃-x"),
            ("Mg(TFSI)2", "Mg(TFSI)₂"),
            ("LiN(SO2CF3)2", "LiN(SO₂CF₃)₂"),
            ("H2O", "H₂O"),
            ("CO2", "CO₂"),
            ("O2-free", "O₂-free"),
            ("H2S", "H₂S"),
            ("S8", "S₈"),
            ("Si/Li6PS5Cl", "Si/Li₆PS₅Cl"),
            ("Si|Li6PS5Cl", "Si|Li₆PS₅Cl"),
            ("NMC811/Li6PS5Cl/Li", "NMC811/Li₆PS₅Cl/Li"),
            ("LFP (LiFePO4).", "LFP (LiFePO₄)."),
            ("LixZryP2S6", "LixZryP₂S₆"),
            # B-22: Bracketed groups & leading stoichiometry prefixes
            ("Li[Ni0.5Mn1.5]O4", "Li[Ni₀.₅Mn₁.₅]O₄"),
            ("Li1.2[Ni0.13Co0.13Mn0.54]O2", "Li₁.₂[Ni₀.₁₃Co₀.₁₃Mn₀.₅₄]O₂"),
            ("K4[Fe(CN)6]", "K₄[Fe(CN)₆]"),
            ("[LiFePO4]", "[LiFePO₄]"),
            ("LiFePO4[1]", "LiFePO₄[1]"),
            ("70Li2S-30P2S5", "70Li₂S-30P₂S₅"),
            ("75Li2S-25P2S5", "75Li₂S-25P₂S₅"),
            ("0.5Li2MnO3-0.5LiNi0.33Co0.33Mn0.33O2", "0.5Li₂MnO₃-0.5LiNi₀.₃₃Co₀.₃₃Mn₀.₃₃O₂"),
            ("2H2O", "2H₂O"),
            ("CaCN2", "CaCN₂"),
            # Fractional stoichiometry & slash-separated composites
            ("LiNi1/3Co1/3Mn1/3O2", "LiNi₁/₃Co₁/₃Mn₁/₃O₂"),
            ("LiNi1/3Co1/3Mn1/3O2-based", "LiNi₁/₃Co₁/₃Mn₁/₃O₂-based"),
            ("Na2/3Ni1/3Mn2/3O2", "Na₂/₃Ni₁/₃Mn₂/₃O₂"),
            ("Li7La3Zr0.4Hf0.4Sn0.4Sc0.4Ta0.4O12", "Li₇La₃Zr₀.₄Hf₀.₄Sn₀.₄Sc₀.₄Ta₀.₄O₁₂"),
            ("Li2O/Li3N", "Li₂O/Li₃N"),
            ("LiCoO2/1M", "LiCoO₂/1M"),
            ("LiFePO4/2H2O", "LiFePO₄/2H₂O"),
        ],
    )
    def test_chemical_formulas(self, raw: str, expected: str) -> None:
        assert format_chem_text(raw) == expected


class TestIonsAndElectrochemistryUnits:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Li+ transport", "Li⁺ transport"),
            ("Li+/Li", "Li⁺/Li"),
            ("Li+-conducting", "Li⁺-conducting"),
            ("Li + conductivity", "Li⁺ conductivity"),
            ("Na+ and K+ intercalation", "Na⁺ and K⁺ intercalation"),
            ("Mg2+ and Al3+ and Fe3+", "Mg²⁺ and Al³⁺ and Fe³⁺"),
            ("PF6- and BF4- and TFSI- anions", "PF₆⁻ and BF₄⁻ and TFSI⁻ anions"),
            ("PS4 3- unit, P2S6 4− unit, P2S7 4- unit", "PS₄³⁻ unit, P₂S₆⁴⁻ unit, P₂S₇⁴⁻ unit"),
            ("SO4 2- and CO3 2- and PO4 3-", "SO₄²⁻ and CO₃²⁻ and PO₄³⁻"),
            ("F-rich interlayer with F- anion", "F-rich interlayer with F⁻ anion"),
            ("4.2 mAh/cm2", "4.2 mAh/cm²"),
            ("15 mA/cm2 at 25 °C", "15 mA/cm² at 25 °C"),
            ("7.2 mAh cm-2 at 2.55 mA cm-2", "7.2 mAh cm⁻² at 2.55 mA cm⁻²"),
            ("310 Wh kg-1 and 180 mA g-1", "310 Wh kg⁻¹ and 180 mA g⁻¹"),
            ("1.5 mS cm-1 (8.2 × 10-4 S cm-1)", "1.5 mS cm⁻¹ (8.2 × 10⁻⁴ S cm⁻¹)"),
            ("10-8 to 10-5 S/cm", "10⁻⁸ to 10⁻⁵ S/cm"),
            ("1×10-3 S/cm to 1×10-1 S/cm", "1×10⁻³ S/cm to 1×10⁻¹ S/cm"),
            ("2.5 g Ah-1 and 3.4 g/cm3", "2.5 g Ah⁻¹ and 3.4 g/cm³"),
            ("4.2 Ω cm-2 and 200 cm2", "4.2 Ω cm⁻² and 200 cm²"),
            ("10^-4 S cm^-1 and 4.0 mAh/cm^2", "10⁻⁴ S cm⁻¹ and 4.0 mAh/cm²"),
            ("8.17 mS cm −1 at 0.1 mA cm −2", "8.17 mS cm⁻¹ at 0.1 mA cm⁻²"),
            # B-12: Valid scientific notation (already formatted & plain ASCII/Unicode minus)
            ("1×10⁻³ S/cm", "1×10⁻³ S/cm"),
            ("10⁻⁴ S/cm", "10⁻⁴ S/cm"),
            ("10-4 S/cm", "10⁻⁴ S/cm"),
            ("10−4 S/cm", "10⁻⁴ S/cm"),
            ("10-4 S cm-1", "10⁻⁴ S cm⁻¹"),
            ("10-6 Torr", "10⁻⁶ Torr"),
            ("10-5 Pa", "10⁻⁵ Pa"),
            ("10-8 cm2/s", "10⁻⁸ cm²/s"),
            ("10−8 to 10−5 S/cm", "10⁻⁸ to 10⁻⁵ S/cm"),
            ("8.2 × 10−4 S cm-1", "8.2 × 10⁻⁴ S cm⁻¹"),
            # B-22: Lowercase x 10-N, Ohm cm2, and Cr3+/Nb5+/Ta5+/V2+..V5+ cations
            ("1.2 x 10-4", "1.2 x 10⁻⁴"),
            ("1.2 x 10-4 S/cm", "1.2 x 10⁻⁴ S/cm"),
            ("1.2 X 10-4", "1.2 X 10⁻⁴"),
            ("1.2x10-4", "1.2x10⁻⁴"),
            ("1.0 Ohm cm2", "1.0 Ohm cm²"),
            ("2.5 mOhm cm2", "2.5 mOhm cm²"),
            ("Cr3+ doping", "Cr³⁺ doping"),
            ("Nb5+ and Ta5+ dopants", "Nb⁵⁺ and Ta⁵⁺ dopants"),
            ("V2+ / V3+ / V4+ / V5+ redox", "V²⁺ / V³⁺ / V⁴⁺ / V⁵⁺ redox"),
            # En-dash exponents, leading snippet area units, and spaced mA h units
            ("5 mA cm–2 and 5 mAh cm–2", "5 mA cm⁻² and 5 mAh cm⁻²"),
            ("1 mS cm–1 and 2.2 × 10–4 S cm–1", "1 mS cm⁻¹ and 2.2 × 10⁻⁴ S cm⁻¹"),
            ("10–8 to 10–5 S/cm", "10⁻⁸ to 10⁻⁵ S/cm"),
            ("PF6– and PS4 3–", "PF₆⁻ and PS₄³⁻"),
            ("cm2, an areal capacity of 1.17 mAh/cm2", "cm², an areal capacity of 1.17 mAh/cm²"),
            ("m2/g surface area", "m²/g surface area"),
            ("4.0 mA h/cm2 and 180 mA h g-1", "4.0 mA h/cm² and 180 mA h g⁻¹"),
        ],
    )
    def test_ions_and_units(self, raw: str, expected: str) -> None:
        assert format_chem_text(raw) == expected


class TestStrictProtectionsAndEdgeCases:
    @pytest.mark.parametrize(
        "protected",
        [
            # Commercial battery shorthand & cell formats
            "NCM622",
            "NCM811",
            "NCM523",
            "NCM111",
            "NMC811",
            "NMC622",
            "NCA88",
            "CR2032",
            "CR2025",
            "18650",
            "21700",
            "4680",
            "Battery500",
            "Celgard 2400",
            "Nafion 117",
            "PEGDA 700",
            # IPC / CPC classification codes
            "H01M 10/0565",
            "H01M 10/0562",
            "H01M 10/052",
            "H01M10/0565",
            "C01B 25/14",
            # B-22: CPC Section Y codes
            "Y10S 429/00",
            "Y02E 60/10",
            "Y02T 10/70",
            # Patent numbers, family IDs, OpenAlex IDs
            "US11735767B2",
            "US 11735767 B2",
            "US 11,735,767 B2",
            "US-20230318012-A1",
            "US 2024/0047751 A1",
            "WO 2023/008970 A1",
            "WO2023/008970A1",
            "US20250357535A1",
            "CN118983502A",
            "CN 115207312 A",
            "EP4300001A1",
            "EP 4318706 B1",
            "KR 20180114102 A",
            "PCT/KR2019/012251",
            "FAM:CN118000001A",
            "W4415358371",
            "S137773608",
            # Dates (ISO, slash, dot, named-month)
            "2023-08-22",
            "08/22/2023",
            "2025/05/12",
            "2023.08.22",
            "2025-05",
            "22 August 2023",
            "Aug. 22, 2023",
            "29 April 2020",
            # URLs, DOIs, emails, filenames
            "https://doi.org/10.1038/s41586-023-06653-w",
            "https://patents.google.com/patent/US11682790B2/en",
            "doi:10.1038/s41467-025-64356-4",
            "10.1038/s41563-023-01792-x",
            "s41467-025-64356-4.pdf",
            "li_scout_brief.docx",
            # Model IDs
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-4-hydrogen",
            "gpt-4o",
            "claude-3.5-sonnet",
            # Stage / Gate / Tab / Claim / R-group identifiers & numeric ranges
            "Stage 1",
            "S1",
            "S2",
            "S3",
            "G1.1",
            "G2.3",
            "Tab 1",
            "Tier 2",
            "Claim 1",
            "Formula 1",
            "R1",
            "R10",
            "B2B",
            "P2P",
            "10-20 wt%",
            "10-50 µm",
            "10-15 min",
            # B-12: Numeric ranges must never be corrupted into negative powers of 10
            "10-20 mS/cm",
            "10−20 mS/cm",
            "10-50 Pa",
            "10−50 Pa",
            "10-12 Pa",
            "10−20 °C",
            "10−30 wt%",
            "10–20 mS/cm",
            "10–50 Pa",
            "10–20 °C",
            "10–30 wt%",
            "approx 10-20 °C",
            "redox 10-20 mS/cm",
            # B-22: Non-cation voltage/count suffixes & non-chemical acronyms
            "4.5 V+ high-voltage",
            "5 V+ cathode",
            "100 K+ cycles",
            "300 K+ operation",
            "US2",
            "CN2",
            "IN2",
            "VC2",
            "PC2",
            "US2 and CN2 filings (VC2, PC2, IN2)",
            "0.1C to 10C at 4.3 V and -40 °C",
            "F-rich and Cl-doped and C-F bond",
        ],
    )
    def test_strictly_protected_tokens_unchanged(self, protected: str) -> None:
        assert format_chem_text(protected) == protected

    def test_mixed_sentence_formats_chem_and_protects_codes(self) -> None:
        raw = (
            "In H01M 10/0562 (US11682790B2), NCM811||Li cells with Li6PS5Cl and LiPF6 "
            "deliver 4.2 mAh/cm2 and 8.2 × 10-4 S cm-1 in CR2032 vs pouch using "
            "gemini-3.5-flash-lite (https://doi.org/10.1038/s41586-023-06653-w)."
        )
        expected = (
            "In H01M 10/0562 (US11682790B2), NCM811||Li cells with Li₆PS₅Cl and LiPF₆ "
            "deliver 4.2 mAh/cm² and 8.2 × 10⁻⁴ S cm⁻¹ in CR2032 vs pouch using "
            "gemini-3.5-flash-lite (https://doi.org/10.1038/s41586-023-06653-w)."
        )
        formatted = format_chem_text(raw)
        assert formatted == expected
        # Idempotence check
        assert format_chem_text(formatted) == expected

    def test_idempotence_and_helpers(self) -> None:
        samples = [
            "LiFePO4 / Li(Ni0.6Co0.2Mn0.2)O2 / Li6PS5Cl / LiPF6 / Li+ / 3.5 mAh/cm2 / 5 mA cm-2",
            "NCM622 NCM811 CR2032 H01M 10/0565 Y10S 429/00 gemini-3.5-flash-lite",
            "10-20 mS/cm, 10-50 Pa, 10−20 °C, 10−30 wt%, 1×10⁻³ S/cm, 10⁻⁴ S/cm, 1.2 x 10-4",
            "Li[Ni0.5Mn1.5]O4 in 70Li2S-30P2S5 with Cr3+/Nb5+/Ta5+ at 1.0 Ohm cm2 and 4.5 V+ (100 K+ cycles)",
            "US2 CN2 IN2 VC2 PC2",
            "",
        ]
        for s in samples:
            once = format_chem_text(s)
            twice = format_chem_text(once)
            assert once == twice

        assert format_chem_text(None) == ""
        assert format_chem_optional(None) is None
        assert format_chem_optional("LiPF6") == "LiPF₆"
        assert format_chem_value(42) == 42
        assert format_chem_value(3.14) == 3.14
        assert format_chem_value(True) is True
        assert format_chem_value("Li6PS5Cl") == "Li₆PS₅Cl"

        df = pd.DataFrame(
            [
                {
                    "title": "Li6PS5Cl cathode at 4.0 mAh/cm2",
                    "verbatim_quote": "loading of 4.0 mAh/cm2 in Li6PS5Cl",
                    "score": 8.5,
                }
            ]
        )
        fmt_df = format_chem_dataframe(df, exclude_columns=("verbatim_quote",))
        assert fmt_df.loc[0, "title"] == "Li₆PS₅Cl cathode at 4.0 mAh/cm²"
        assert fmt_df.loc[0, "verbatim_quote"] == "loading of 4.0 mAh/cm2 in Li6PS5Cl"
        assert fmt_df.loc[0, "score"] == 8.5

    def test_verify_verbatim_quote_matches_unicode_subscripts_and_superscripts(self) -> None:
        from scouting.extractor import verify_verbatim_quote

        pdf_text = (
            "[Page 3]\n"
            "The Li6PS5Cl separator with H2O < 0.1 ppm delivered 5 mA cm–2 and "
            "LiNi1/3Co1/3Mn1/3O2 achieved 1.17 mAh/cm2 with Li+ transport."
        )
        formatted_quote = format_chem_text(
            "The Li6PS5Cl separator with H2O < 0.1 ppm delivered 5 mA cm–2 and "
            "LiNi1/3Co1/3Mn1/3O2 achieved 1.17 mAh/cm2 with Li+ transport."
        )
        assert "Li₆PS₅Cl" in formatted_quote
        assert "H₂O" in formatted_quote
        assert "LiNi₁/₃Co₁/₃Mn₁/₃O₂" in formatted_quote
        assert "5 mA cm⁻²" in formatted_quote
        assert "Li⁺" in formatted_quote
        assert verify_verbatim_quote(formatted_quote, pdf_text) is True
