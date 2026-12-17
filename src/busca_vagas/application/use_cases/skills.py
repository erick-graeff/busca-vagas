"""Mapa de habilidades: grava as vagas notificadas e mantém a tabela de habilidades.

O "banco" é um KeyValueStore com duas tabelas (namespaces), pensadas para uma futura UI:

- "postings": uma linha por vaga notificada (dados da vaga, notas, avaliação e habilidades).
- "skills": uma linha por habilidade, recalculada a partir de "postings" a cada vaga nova.
  `priority` vem da demanda nas vagas; `known` diz se você já domina a habilidade
  (deduzido pela IA, até você marcar à mão: `known_source` = "voce"). `category` e `area` vêm do
  quadro ou, se vazias lá, da IA.
"""

from collections.abc import Callable, Iterable
from dataclasses import asdict
from datetime import datetime
from typing import Any

from busca_vagas.application.ports.skills import SkillsBoard, SkillsSync
from busca_vagas.application.ports.storage import KeyValueStore
from busca_vagas.application.use_cases.classify_skills import SkillClassifier
from busca_vagas.application.use_cases.match_jobs import MatchJobs, parse_skills
from busca_vagas.domain.filtering import score
from busca_vagas.domain.models import Posting, ScoredPosting
from busca_vagas.domain.rules import FilterRules
from busca_vagas.domain.skills import (
    KnownSource,
    SkillLabels,
    SkillSettings,
    aggregate,
    area_priorities,
    known_by_ai,
    skill_slug,
)

POSTINGS_TABLE = "postings"
SKILLS_TABLE = "skills"
USER_FIELDS = ("known", "known_source", "notes", "category", "area")  # sobrevivem ao recálculo


class SkillsCatalog:
    def __init__(
        self,
        db: KeyValueStore,
        settings: SkillSettings | None = None,
        clock: Callable[[], datetime] = datetime.now,
    ):
        self._db = db
        self._settings = settings or SkillSettings()
        self._clock = clock

    # --- vagas ---------------------------------------------------------------------------

    def record(self, r: ScoredPosting) -> None:
        """Grava (ou atualiza) a vaga. Uma avaliação com erro não apaga a anterior."""
        p, now = r.posting, self._clock().isoformat()
        previous = self._db.get(POSTINGS_TABLE, p.key) or {}
        row = {
            "key": p.key,
            "source": p.source,
            "company": p.company,
            "title": p.title,
            "url": p.url,
            "location": p.location,
            "workplace_type": p.workplace_type,
            "published_at": p.published_at.isoformat() if p.published_at else None,
            "first_seen": previous.get("first_seen", now),
            "updated_at": now,
            "filter_score": r.score,
            "matched": list(r.matched),
            "ai": previous.get("ai"),
            "skills": previous.get("skills", []),
        }
        if r.match and r.match.ok:
            m = r.match
            row["ai"] = {
                "score": m.score,
                "job_summary": m.job_summary,
                "summary": m.summary,
                "strengths": m.strengths,
                "gaps": m.gaps,
            }
            row["skills"] = [asdict(s) for s in m.skills]
        self._db.set(POSTINGS_TABLE, p.key, row)

    def reprocess(
        self, postings: Iterable[Posting], rules: FilterRules, matcher: MatchJobs
    ) -> tuple[list[str], list[str]]:
        """Reavalia vagas com a IA (ex.: depois de mudar o prompt) e recalcula as habilidades.
        Devolve (keys gravadas, falhas "key: erro")."""
        done, failed = [], []
        for p in postings:
            scored = score(p, rules) or ScoredPosting(posting=p, score=0)  # o filtro pode ter mudado
            scored.match = matcher.match(p)
            if scored.match.ok:
                self.record(scored)
                done.append(p.key)
            else:
                failed.append(f"{p.key}: {scored.match.error}")
        self.rebuild()
        return done, failed

    # --- habilidades ---------------------------------------------------------------------

    def rebuild(self) -> list[dict[str, Any]]:
        """Recalcula a tabela de habilidades a partir das vagas, mantendo o que a pessoa marcou."""
        rows = self._db.items(POSTINGS_TABLE)
        stats = aggregate({k: parse_skills(r.get("skills")) for k, r in rows.items()}, self._settings)
        previous = self._db.items(SKILLS_TABLE)
        now = self._clock().isoformat()

        result = []
        for s in stats:
            old = previous.get(s.slug, {})
            row = {**asdict(s), "priority": str(s.priority)}
            row.update(self._known(old, known_by_ai(s)))
            row["updated_at"] = old.get("updated_at") if _same(old, row) else now
            result.append(row)
            if row != old:
                self._db.set(SKILLS_TABLE, s.slug, row)
        current = {r["slug"] for r in result}
        for slug, old in previous.items():  # não aparece mais em nenhuma vaga (ex.: apelido novo)
            if slug in current:
                continue
            if old.get("known_source") == KnownSource.USER or old.get("notes"):  # guarda o que você marcou
                row = {
                    **old,
                    "postings": [],
                    "required_in": 0,
                    "optional_in": 0,
                    "has_votes": 0,
                    "gap_votes": 0,
                    "priority_score": 0,
                    "priority": "baixa",
                }
                if row != old:
                    self._db.set(SKILLS_TABLE, slug, {**row, "updated_at": now})
            else:
                self._db.delete(SKILLS_TABLE, slug)
        return result

    def set_known(self, name: str, known: bool | None) -> dict[str, Any]:
        """Marca à mão se você domina a habilidade. None = volta a usar a avaliação da IA."""
        slug = skill_slug(name)
        row = self._db.get(SKILLS_TABLE, slug)
        if row is None:
            raise KeyError(name)
        if known is None:
            ai = known_by_ai_row(row)
            row.update(known=ai, known_source=KnownSource.AI.value if ai is not None else None)
        else:
            row.update(known=known, known_source=KnownSource.USER.value)
        row["updated_at"] = self._clock().isoformat()
        self._db.set(SKILLS_TABLE, slug, row)
        return row

    def sync(
        self,
        board: SkillsBoard,
        min_postings: int = 2,
        *,
        classifier: SkillClassifier | None = None,
        dry_run: bool = False,
    ) -> SkillsSync:
        """Traz do quadro o que você marcou (vale mais que a IA e que a marca local) e manda a
        demanda das habilidades pedidas em ao menos `min_postings` vagas. As que ainda não têm
        categoria ou área passam pelo `classifier`; a simulação não gasta a IA."""
        changed = {}
        for name, known in board.marks().items():
            row = self._db.get(SKILLS_TABLE, skill_slug(name))
            if row is None:  # habilidade que só existe no quadro
                continue
            if row.get("known") is known and row.get("known_source") == KnownSource.USER:
                continue
            changed[row["name"]] = known
            if not dry_run:
                self.set_known(name, known)

        rows = [{**r, "listed": len(r["postings"]) >= min_postings} for r in self.skills()]
        on_board = {skill_slug(name): labels for name, labels in board.labels().items()}
        for row in rows:
            _fill(row, on_board.get(row["slug"], SkillLabels()), overwrite=True)
        pending = [
            r for r in rows if (r["listed"] or r["slug"] in on_board) and not (r["category"] and r["area"])
        ]
        classified, error = {}, ""
        if classifier and pending and not dry_run:
            found, error = classifier.classify([r["name"] for r in pending])
            for row in pending:
                if row["slug"] in found:
                    _fill(row, found[row["slug"]])
                    classified[row["name"]] = SkillLabels(row["category"], row["area"])
        if not dry_run:
            self._save_labels(rows)

        postings = {k: parse_skills(p.get("skills")) for k, p in self.postings().items()}
        priorities = area_priorities(postings, {r["slug"]: r["area"] for r in rows}, self._settings)
        for row in rows:
            row["area_priority"] = str(priorities.get(row["area"], ""))

        result = board.push(rows, dry_run=dry_run)
        result.marks, result.classified, result.classify_error = changed, classified, error
        return result

    def _save_labels(self, rows: Iterable[dict[str, Any]]) -> None:
        with self._db.batch():
            for row in rows:
                saved = self._db.get(SKILLS_TABLE, row["slug"])
                labels = {"category": row["category"], "area": row["area"]}
                if any(saved.get(k, "") != v for k, v in labels.items()):
                    self._db.set(SKILLS_TABLE, row["slug"], {**saved, **labels})

    def skills(self) -> list[dict[str, Any]]:
        rows = self._db.items(SKILLS_TABLE).values()
        return sorted(rows, key=lambda r: (-r["priority_score"], -len(r["postings"]), r["name"].lower()))

    def postings(self) -> dict[str, dict[str, Any]]:
        return self._db.items(POSTINGS_TABLE)

    @staticmethod
    def _known(old: dict[str, Any], ai: bool | None) -> dict[str, Any]:
        kept = {k: old[k] for k in USER_FIELDS if k in old}
        if kept.get("known_source") == KnownSource.USER:
            return kept
        source = KnownSource.AI.value if ai is not None else None
        return {**kept, "known": ai, "known_source": source}


def _fill(row: dict[str, Any], labels: SkillLabels, *, overwrite: bool = False) -> None:
    for field, value in (("category", labels.category), ("area", labels.area)):
        current = row.get(field, "")
        row[field] = value if value and (overwrite or not current) else current


def _same(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """Mesmo conteúdo, ignorando updated_at (que só muda quando algo muda)."""
    strip = lambda r: {k: v for k, v in r.items() if k != "updated_at"}  # noqa: E731
    return bool(old) and strip(old) == strip(new)


def known_by_ai_row(row: dict[str, Any]) -> bool | None:
    has, gap = row.get("has_votes", 0), row.get("gap_votes", 0)
    return None if not (has or gap) else has > gap
