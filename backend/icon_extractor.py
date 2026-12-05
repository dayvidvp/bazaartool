"""On-demand official item artwork extractor from local The Bazaar Unity bundles."""

from __future__ import annotations

import html
import logging
import re
import threading
import warnings
from collections import OrderedDict
from pathlib import Path
from typing import Any

from PIL import Image
from rapidfuzz import fuzz

from .gamedata import CardItem, GameData, SkillCard

logger = logging.getLogger(__name__)

HERO_TO_BUNDLE = {
    "Dooley": "card_dooley_assets_all.bundle",
    "Pygmalien": "card_pygmalien_assets_all.bundle",
    "Vanessa": "card_vanessa_assets_all.bundle",
    "Mak": "card_mak_assets_all.bundle",
    "Stelle": "card_stelle_assets_all.bundle",
    "Jules": "card_jules_assets_all.bundle",
    "Karnok": "card_karnok_assets_all.bundle",
    "Common": "card_common_assets_all.bundle",
}

HERO_CODE_TO_BUNDLE = {
    "DOO": "card_dooley_assets_all.bundle",
    "PYG": "card_pygmalien_assets_all.bundle",
    "VAN": "card_vanessa_assets_all.bundle",
    "MAK": "card_mak_assets_all.bundle",
    "STE": "card_stelle_assets_all.bundle",
    "JUL": "card_jules_assets_all.bundle",
    "KAR": "card_karnok_assets_all.bundle",
    "COM": "card_common_assets_all.bundle",
    "NEU": "card_neutral_assets_all.bundle",
    "ADV": "card_adventure_assets_all.bundle",
    "DRG": "card_thedragons_assets_all.bundle",
}

FALLBACK_BUNDLES = [
    "card_common_assets_all.bundle",
    "card_neutral_assets_all.bundle",
    "card_adventure_assets_all.bundle",
    "card_thedragons_assets_all.bundle",
    "card_vanessa_assets_all.bundle",
    "card_pygmalien_assets_all.bundle",
    "card_dooley_assets_all.bundle",
    "card_mak_assets_all.bundle",
    "card_stelle_assets_all.bundle",
    "card_jules_assets_all.bundle",
    "card_karnok_assets_all.bundle",
]

_RE_MAT = re.compile(rb"CF_[SML]_(?:([A-Z]{2,4})_)?([A-Za-z0-9_]+)\.mat")
_RE_ARTKEY_ASSET = re.compile(rb"([0-9a-f]{32}).{1,12}?([A-Za-z0-9_]+)_CardData\.asset", re.DOTALL)
_RE_UNITY_VER = re.compile(rb"(\d{4}\.\d+\.\d+[a-z]\d+|\d{3,4}\.\d+\.\d+[a-z]\d+)")

_STEM_ALIASES: dict[str, tuple[str, ...]] = {
    "thecore": ("powercore",),
    "premiumgreenpiggles": ("premiumcollectorseditionpigglesgreen",),
    "premiumredpiggles": ("premiumcollectorseditionpigglesred",),
    "premiumorangepiggles": ("premiumcollectorseditionpigglesorange",),
    "premiumyellowpiggles": ("premiumcollectorseditionpigglesyellow",),
    "premiumbluepiggles": ("premiumcollectorseditionpigglesblue",),
    "epicureanchocolate": ("epicepicureanchocolate",),
    "oldsaltclaw": ("crubbylobster", "crabbylobster"),
    "bluenanas": ("bluebananas", "bananas"),
    "bagpipes": ("bagpipe",),
    "wristwarrior": ("hitbit",),
    "hypergreens": ("juiecerbro", "juicerbro"),
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


class IconExtractor:
    """Extracts and caches WebP card artwork from local Addressables bundles."""

    def __init__(
        self,
        gamedata: GameData,
        bazaar_data_dir: Path | None,
        icons_dir: Path,
    ) -> None:
        self.gamedata = gamedata
        self.bazaar_data_dir = bazaar_data_dir
        self.icons_dir = icons_dir
        self.icons_dir.mkdir(parents=True, exist_ok=True)
        marker = self.icons_dir / ".rgb_v3"
        if not marker.exists():
            for old_webp in self.icons_dir.glob("*.webp"):
                try:
                    old_webp.unlink()
                except Exception:
                    pass
            marker.write_text("ok", encoding="utf-8")
        self._lock = threading.Lock()
        self._missing_ids: set[str] = set()
        self._missing_skill_ids: set[str] = set()
        self._artkey_info: dict[str, tuple[str, str, str]] = {}  # art_key -> (mat_stem, hero_code, card_stem)
        self._env_cache: OrderedDict[str, tuple[Any, dict[str, Any], dict[str, Any]]] = OrderedDict()
        self._skill_env: Any | None = None
        self._skill_idx: dict[str, Any] | None = None
        self._skill_stem_idx: dict[str, Any] | None = None
        self._unity_version: str = self._detect_unity_version()
        self._load_catalog()

    def _detect_unity_version(self) -> str:
        if not self.bazaar_data_dir:
            return "6000.3.27f2"
        ggm = self.bazaar_data_dir / "globalgamemanagers"
        if ggm.exists():
            try:
                head = ggm.read_bytes()[:256]
                m = _RE_UNITY_VER.search(head)
                if m:
                    return m.group(1).decode("ascii")
            except Exception:
                pass
        return "6000.3.27f2"

    def _load_catalog(self) -> None:
        if not self.bazaar_data_dir:
            return
        cat_path = self.bazaar_data_dir / "StreamingAssets" / "aa" / "catalog.bin"
        if not cat_path.exists():
            return
        try:
            raw = cat_path.read_bytes()
            for m in _RE_ARTKEY_ASSET.finditer(raw):
                ak = m.group(1).decode("ascii")
                card_stem = m.group(2).decode("ascii", errors="ignore")
                before = raw[max(0, m.start() - 160) : m.start()]
                after = raw[m.end() : min(len(raw), m.end() + 160)]
                mat_candidates = list(_RE_MAT.finditer(before))[-2:] + list(_RE_MAT.finditer(after))[:2]
                hero_code = ""
                mat_stem = ""
                best_ratio = 0.0
                n_card = _norm(card_stem)
                for mm in mat_candidates:
                    h_code = (mm.group(1) or b"").decode("ascii", errors="ignore").upper()
                    cand_mat = mm.group(2).decode("ascii", errors="ignore")
                    n_mat = _norm(cand_mat)
                    if not hero_code and h_code:
                        hero_code = h_code
                    if not n_mat or not n_card:
                        continue
                    ratio = fuzz.ratio(n_mat, n_card)
                    close = (
                        n_mat[:5] == n_card[:5]
                        or n_card in n_mat
                        or n_mat in n_card
                        or ratio >= 76.0
                    )
                    if close and ratio >= best_ratio:
                        best_ratio = ratio
                        mat_stem = cand_mat
                        if h_code:
                            hero_code = h_code
                self._artkey_info[ak] = (mat_stem, hero_code, card_stem)
        except Exception as exc:
            logger.warning("Kon catalog.bin niet indexeren voor icons: %s", exc)

    def _candidate_bundles(self, card: CardItem) -> list[Path]:
        if not self.bazaar_data_dir:
            return []
        aa_dir = self.bazaar_data_dir / "StreamingAssets" / "aa" / "StandaloneWindows64"
        if not aa_dir.is_dir():
            return []

        names: list[str] = []
        info = self._artkey_info.get(card.art_key)
        if info and info[1] in HERO_CODE_TO_BUNDLE:
            names.append(HERO_CODE_TO_BUNDLE[info[1]])
        for h in card.heroes:
            b = HERO_TO_BUNDLE.get(h)
            if b and b not in names:
                names.append(b)
        for b in FALLBACK_BUNDLES:
            if b not in names:
                names.append(b)

        return [aa_dir / n for n in names if (aa_dir / n).exists()]

    def _load_bundle_index(
        self, bundle_path: Path
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        key = str(bundle_path)
        if key in self._env_cache:
            self._env_cache.move_to_end(key)
            _, exact_idx, stem_idx = self._env_cache[key]
            return exact_idx, stem_idx

        import UnityPy

        UnityPy.config.FALLBACK_UNITY_VERSION = self._unity_version
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            env = UnityPy.load(key)

        exact_idx: dict[str, Any] = {}
        stem_idx: dict[str, Any] = {}
        tex_by_pid: dict[int, Any] = {}
        for obj in env.objects:
            if obj.type.name != "Texture2D":
                continue
            data = obj.read()
            name = (getattr(data, "m_Name", "") or "").strip()
            if not name:
                continue
            tex_by_pid[int(obj.path_id)] = obj
            low = name.lower()
            if (
                low.startswith("fx_")
                or low.endswith(("_mask", "_mask_t", "_m", "_n", "_normal", "_foil", "_flowmap"))
                or "mask" in low
                or "flowmap" in low
            ):
                continue

            is_diffuse = bool(re.search(r"(_d\d*|_t)$", low))
            base = re.sub(r"(_d\d*|_t|_diffuse|_art)$", "", name, flags=re.IGNORECASE)
            stem = re.sub(r"^(?:CF|PNG)_[SML]_(?:[A-Za-z]{2,4}_)?", "", base, flags=re.IGNORECASE)
            stem_no_paren = re.sub(r"\s*\(\d+\)$", "", stem).strip()
            stem_no_digits = re.sub(r"\d+$", "", stem_no_paren).strip()

            if is_diffuse:
                exact_idx[low] = obj
                ns = _norm(stem)
                if ns:
                    stem_idx[ns] = obj
                nsp = _norm(stem_no_paren)
                if nsp:
                    stem_idx.setdefault(nsp, obj)
                nsd = _norm(stem_no_digits)
                if nsd:
                    stem_idx.setdefault(nsd, obj)
            else:
                ns = _norm(stem)
                if ns:
                    stem_idx.setdefault(ns, obj)
                nsp = _norm(stem_no_paren)
                if nsp:
                    stem_idx.setdefault(nsp, obj)
                nsd = _norm(stem_no_digits)
                if nsd:
                    stem_idx.setdefault(nsd, obj)

        # Resolve Material -> _MainTex links (e.g. DisplayCase -> CF_M_DisplayCase_Belt_D)
        for obj in env.objects:
            if obj.type.name != "Material":
                continue
            mat = obj.read()
            mname = (getattr(mat, "m_Name", "") or "").strip()
            if not mname.upper().startswith("CF_"):
                continue
            tex_envs = getattr(getattr(mat, "m_SavedProperties", None), "m_TexEnvs", None) or {}
            items_iter = tex_envs.items() if isinstance(tex_envs, dict) else tex_envs
            main_tex_obj = None
            for k, v in items_iter:
                if k in ("_MainTex", "_BaseMap", "_Texture", "_CardArt"):
                    tex = getattr(v, "m_Texture", None)
                    pid = int(getattr(tex, "path_id", 0) or 0) if tex else 0
                    if pid in tex_by_pid:
                        main_tex_obj = tex_by_pid[pid]
                        break
            if main_tex_obj is not None:
                mstem = re.sub(r"^CF_[SML]_(?:[A-Za-z]{2,4}_)?", "", mname, flags=re.IGNORECASE)
                nm = _norm(mstem)
                if nm:
                    stem_idx.setdefault(nm, main_tex_obj)
                exact_idx.setdefault(f"{mname.lower()}_d", main_tex_obj)

        self._env_cache[key] = (env, exact_idx, stem_idx)
        while len(self._env_cache) > 2:
            self._env_cache.popitem(last=False)
        return exact_idx, stem_idx

    def _match_card_in_indices(
        self,
        card: CardItem,
        exact_idx: dict[str, Any],
        stem_idx: dict[str, Any],
    ) -> Any | None:
        info = self._artkey_info.get(card.art_key)
        size_code = (card.size or "S")[0].lower()

        # Priority 1: card_stem (from <Stem>_CardData.asset in catalog.bin)
        if info:
            mat_stem, hero_code, card_stem = info
            if card_stem:
                if hero_code:
                    prefix = f"cf_{size_code}_{hero_code.lower()}_{card_stem.lower()}"
                    for suffix in ("_d", "_d1", "_d2", "_t"):
                        ek = prefix + suffix
                        if ek in exact_idx:
                            return exact_idx[ek]
                nc = _norm(card_stem)
                if nc and nc in stem_idx:
                    return stem_idx[nc]
                for alias in _STEM_ALIASES.get(nc, ()):
                    if alias in stem_idx:
                        return stem_idx[alias]

        # Priority 2: internal_name / title (+ explicit bundle aliases)
        for raw_name in (card.internal_name, card.title):
            st = _norm(raw_name)
            if st and st in stem_idx:
                return stem_idx[st]
            for alias in _STEM_ALIASES.get(st, ()):
                if alias in stem_idx:
                    return stem_idx[alias]

        # Priority 3: validated mat_stem (e.g. DoodleGlas -> Badblocker, BuisnessCard -> Business Card)
        if info:
            mat_stem, hero_code, _card_stem = info
            if mat_stem:
                if hero_code:
                    prefix = f"cf_{size_code}_{hero_code.lower()}_{mat_stem.lower()}"
                    for suffix in ("_d", "_d1", "_d2", "_t"):
                        ek = prefix + suffix
                        if ek in exact_idx:
                            return exact_idx[ek]
                nm = _norm(mat_stem)
                if nm and nm in stem_idx:
                    return stem_idx[nm]
                for alias in _STEM_ALIASES.get(nm, ()):
                    if alias in stem_idx:
                        return stem_idx[alias]
        return None

    def _find_texture_obj(self, card: CardItem, bundle_path: Path) -> Any | None:
        exact_idx, stem_idx = self._load_bundle_index(bundle_path)
        return self._match_card_in_indices(card, exact_idx, stem_idx)

    def get_or_extract_icon(self, card: CardItem) -> Path | None:
        out_path = self.icons_dir / f"{card.id}.webp"
        if out_path.exists():
            return out_path
        if card.id in self._missing_ids:
            return None

        with self._lock:
            if out_path.exists():
                return out_path
            if card.id in self._missing_ids:
                return None

            bundles = self._candidate_bundles(card)
            if not bundles:
                self._missing_ids.add(card.id)
                return None

            for bpath in bundles:
                try:
                    obj = self._find_texture_obj(card, bpath)
                    if obj is None:
                        continue
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        img: Image.Image = obj.read().image
                    # Drop Unity alpha channel (used for emissive/parallax mask, not transparency)
                    img = img.convert("RGB")
                    max_h = 240
                    if img.height > max_h:
                        new_w = max(1, int(img.width * (max_h / img.height)))
                        img = img.resize((new_w, max_h), Image.Resampling.LANCZOS)
                    tmp_path = out_path.with_suffix(".tmp.webp")
                    img.save(tmp_path, format="WEBP", quality=86, method=4)
                    tmp_path.replace(out_path)
                    return out_path
                except Exception as exc:
                    logger.debug("Icon extract fout voor %s in %s: %s", card.title, bpath.name, exc)

            self._missing_ids.add(card.id)
            return None

    def get_bundle_paths(self, hero: str = "") -> list[Path]:
        if not self.bazaar_data_dir:
            return []
        aa_dir = self.bazaar_data_dir / "StreamingAssets" / "aa" / "StandaloneWindows64"
        if not aa_dir.is_dir():
            return []
        names: list[str] = []
        if hero and hero in HERO_TO_BUNDLE:
            names.append(HERO_TO_BUNDLE[hero])
        for b in FALLBACK_BUNDLES:
            if b not in names:
                names.append(b)
        return [aa_dir / n for n in names if (aa_dir / n).exists()]

    def iter_bundle_card_textures(self, bundle_path: Path) -> list[tuple[CardItem, Image.Image]]:
        """Return (CardItem, opaque RGB Image) pairs for all playable items matched in bundle_path."""
        out: list[tuple[CardItem, Image.Image]] = []
        decoded_by_path_id: dict[int, Image.Image] = {}
        with self._lock:
            exact_idx, stem_idx = self._load_bundle_index(bundle_path)
            for card in self.gamedata.playable_items:
                if card.title.startswith("[DEBUG]"):
                    continue
                obj = self._match_card_in_indices(card, exact_idx, stem_idx)
                if obj is None:
                    continue
                pid = int(obj.path_id)
                if pid not in decoded_by_path_id:
                    try:
                        with warnings.catch_warnings():
                            warnings.simplefilter("ignore")
                            decoded_by_path_id[pid] = obj.read().image.convert("RGB")
                    except Exception:
                        continue
                out.append((card, decoded_by_path_id[pid]))
        return out

    def fallback_svg(self, card: CardItem) -> str:
        words = [w for w in re.split(r"[\s\-]+", card.title) if w]
        initials = "".join(w[0].upper() for w in words[:2]) or "?"
        hero = card.heroes[0] if card.heroes else "Common"
        palette = {
            "Vanessa": ("#2c1b29", "#e06c75"),
            "Pygmalien": ("#2b2316", "#e6b84c"),
            "Dooley": ("#162636", "#56b6c2"),
            "Mak": ("#172920", "#5fc987"),
            "Stelle": ("#1f2136", "#8c9eff"),
            "Jules": ("#2b1e2e", "#d774ff"),
            "Karnok": ("#2c1d19", "#e08758"),
        }.get(hero, ("#1e2532", "#8e9cb2"))
        bg, fg = palette
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
            f'<rect width="128" height="128" rx="14" fill="{bg}"/>'
            f'<rect x="3" y="3" width="122" height="122" rx="12" fill="none" stroke="{fg}" stroke-opacity="0.45" stroke-width="3"/>'
            f'<text x="64" y="74" text-anchor="middle" font-family="system-ui,sans-serif" '
            f'font-size="42" font-weight="700" fill="{fg}">{html.escape(initials)}</text>'
            f"</svg>"
        )

    def _load_skill_bundle_index(self) -> tuple[dict[str, Any], dict[str, Any]]:
        if self._skill_idx is not None and self._skill_stem_idx is not None:
            return self._skill_idx, self._skill_stem_idx
        if not self.bazaar_data_dir:
            self._skill_idx, self._skill_stem_idx = {}, {}
            return self._skill_idx, self._skill_stem_idx

        bpath = (
            self.bazaar_data_dir
            / "StreamingAssets"
            / "aa"
            / "StandaloneWindows64"
            / "skills_assets_all.bundle"
        )
        if not bpath.exists():
            self._skill_idx, self._skill_stem_idx = {}, {}
            return self._skill_idx, self._skill_stem_idx

        import UnityPy

        UnityPy.config.FALLBACK_UNITY_VERSION = self._unity_version
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            env = UnityPy.load(str(bpath))
        self._skill_env = env

        idx: dict[str, Any] = {}
        stem_idx: dict[str, Any] = {}
        for obj in env.objects:
            if obj.type.name != "Texture2D":
                continue
            data = obj.read()
            name = (getattr(data, "m_Name", "") or "").strip()
            if not name:
                continue
            low = name.lower()
            idx[low] = obj
            stem_idx[_norm(name)] = obj
        self._skill_idx = idx
        self._skill_stem_idx = stem_idx
        return idx, stem_idx

    def _find_skill_texture_obj(self, skill: SkillCard) -> Any | None:
        idx, stem_idx = self._load_skill_bundle_index()
        if not idx:
            return None
        ak = re.sub(r"\.png$", "", (skill.art_key or "").strip(), flags=re.IGNORECASE)
        if ak:
            low = ak.lower()
            if low in idx:
                return idx[low]
            nak = _norm(ak)
            if nak in stem_idx:
                return stem_idx[nak]
        for cand in (f"icon_skill_{_norm(skill.title)}", _norm(skill.title)):
            if cand and cand in stem_idx:
                return stem_idx[cand]
        return None

    def get_or_extract_skill_icon(self, skill: SkillCard) -> Path | None:
        out_path = self.icons_dir / f"skill_{skill.id}.webp"
        if out_path.exists():
            return out_path
        if skill.id in self._missing_skill_ids:
            return None

        with self._lock:
            if out_path.exists():
                return out_path
            if skill.id in self._missing_skill_ids:
                return None
            obj = self._find_skill_texture_obj(skill)
            if obj is None:
                self._missing_skill_ids.add(skill.id)
                return None
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    img: Image.Image = obj.read().image.convert("RGB")
                max_sz = 192
                if img.width > max_sz or img.height > max_sz:
                    img = img.resize((max_sz, max_sz), Image.Resampling.LANCZOS)
                tmp_path = out_path.with_suffix(".tmp.webp")
                img.save(tmp_path, format="WEBP", quality=86, method=4)
                tmp_path.replace(out_path)
                return out_path
            except Exception as exc:
                logger.debug("Skill icon extract fout voor %s: %s", skill.title, exc)
                self._missing_skill_ids.add(skill.id)
                return None

    def iter_skill_textures(self) -> list[tuple[SkillCard, Image.Image]]:
        """Return (SkillCard, opaque RGB Image) pairs for all skills matched in skills_assets_all.bundle."""
        out: list[tuple[SkillCard, Image.Image]] = []
        decoded_by_pid: dict[int, Image.Image] = {}
        with self._lock:
            idx, _ = self._load_skill_bundle_index()
            if not idx:
                return out
            for sk in self.gamedata.playable_skills:
                if not sk.is_playable or sk.title.startswith("[DEBUG]"):
                    continue
                obj = self._find_skill_texture_obj(sk)
                if obj is None:
                    continue
                pid = int(obj.path_id)
                if pid not in decoded_by_pid:
                    try:
                        with warnings.catch_warnings():
                            warnings.simplefilter("ignore")
                            decoded_by_pid[pid] = obj.read().image.convert("RGB")
                    except Exception:
                        continue
                out.append((sk, decoded_by_pid[pid]))
        return out

    def fallback_skill_svg(self, skill: SkillCard) -> str:
        words = [w for w in re.split(r"[\s\-]+", skill.title) if w]
        initials = "".join(w[0].upper() for w in words[:2]) or "?"
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
            f'<circle cx="64" cy="64" r="60" fill="#1e2532" stroke="#f0b429" stroke-width="4"/>'
            f'<text x="64" y="76" text-anchor="middle" font-family="system-ui,sans-serif" '
            f'font-size="40" font-weight="700" fill="#f7d070">{html.escape(initials)}</text>'
            f"</svg>"
        )
