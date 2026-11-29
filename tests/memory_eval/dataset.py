"""Synthetic, reproducible memory-retrieval evaluation dataset.

Every user, workspace, project and memory here is invented. No real
person or production record is used. The dataset is code (not a data
file) so it is versioned and reviewed with the retrieval logic it
measures.

Users: ``u1`` (main subject, two workspaces), ``u2`` (a different account
with deliberately overlapping topics: every hit of ``u2`` in ``u1``'s
results is a leak), ``u3`` (a member of ``u1``'s workspace with own
memories).

Seed operations are applied in order. Keys name memories; queries name
the keys they expect (``relevant``, as groups: any member of a group
satisfies it, and a second member in the results is a *duplicate*) and
keys that must never be returned (``forbidden``, with a reason).
"""
import random
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Seed:
    op: str  # save | update | archive | delete | expire
    key: str
    user: str = "u1"
    content: str = ""
    kw: dict = field(default_factory=dict)  # save options; project/workspace given by name


@dataclass(frozen=True)
class Query:
    qid: str
    user: str
    text: str
    relevant: tuple[tuple[str, ...], ...]
    forbidden: dict[str, str] = field(default_factory=dict)  # key -> reason
    project: str | None = None
    agent_id: str | None = None
    category: str = "general"


S = Seed
SEEDS: list[Seed] = [
    # --- u1, user-wide stable facts and preferences -------------------
    S("save", "coffee", content="Drinks an oat-milk flat white espresso every morning", kw={"kind": "preference"}),
    S("save", "coffee_dup", content="Every morning drinks an espresso flat white with oat milk", kw={"kind": "preference"}),
    S("save", "lang", content="Prefers Rust for new backend services", kw={"kind": "preference"}),
    S("save", "editor", content="Uses neovim as the main editor with a light theme", kw={"kind": "preference"}),
    S("save", "pet", content="Has a beagle puppy named Pixel", kw={"kind": "fact"}),
    S("save", "diet", content="Vegetarian and allergic to peanuts", kw={"kind": "fact"}),
    S("save", "style", content="Wants concise answers without long introductions", kw={"kind": "preference"}),
    S("save", "music", content="Plays jazz piano on weekends", kw={"kind": "fact"}),
    S("save", "ticket", content="Tracking issue ZX-4417 covers the invoice export bug", kw={"kind": "note"}),
    S("save", "laptop", content="Work laptop hostname is orca-7731", kw={"kind": "fact"}),
    S("save", "manager", content="Reports to a manager called Morrow in the platform team", kw={"kind": "fact"}),
    # Contradiction (numbers): the newer statement must win.
    S("save", "team_old", content="The platform team has 5 engineers", kw={"kind": "fact"}),
    S("save", "team_new", content="The platform team has 8 engineers", kw={"kind": "fact"}),
    # Contradiction (polarity), the newer statement wins.
    S("save", "meet_old", content="Likes morning standup meetings", kw={"kind": "preference"}),
    S("save", "meet_new", content="Does not like morning standup meetings", kw={"kind": "preference"}),
    # Agent-inferred contradiction loses to a user-stated memory even if newer.
    S("save", "flight_user", content="Prefers aisle seats on long flights", kw={"kind": "preference"}),
    S("save", "flight_agent", content="Does not prefer aisle seats on long flights",
      kw={"kind": "note", "source": "agent"}),
    # Updated in place: only the new wording may be recalled.
    S("save", "city", content="Lives in Porto and works remotely", kw={"kind": "fact"}),
    S("update", "city", content="Lives in Ghent and works remotely"),
    # Lifecycle: expired, archived and deleted memories are never recalled.
    S("save", "trip_expired", content="Flight to the Oslo airport is on Friday", kw={"tier": "short_term"}),
    S("expire", "trip_expired"),
    S("save", "db_archived", content="Old database choice was MySQL for billing", kw={"kind": "decision"}),
    S("archive", "db_archived"),
    S("save", "budget_deleted", content="Monthly cloud budget is 900 dollars", kw={"kind": "fact"}),
    S("delete", "budget_deleted"),
    # --- u1, project / workspace / agent scopes -----------------------
    S("save", "p1_db", content="Project Atlas stores billing data in PostgreSQL 16", kw={"project": "P1"}),
    S("save", "p1_deploy", content="Atlas deploys to the staging kubernetes cluster every Tuesday", kw={"project": "P1"}),
    S("save", "p1_tests", content="Atlas requires pytest coverage above 85 percent", kw={"project": "P1"}),
    S("save", "p1b_db", content="Project Beacon uses SQLite only for local prototypes", kw={"project": "P1b"}),
    S("save", "w1_budget", content="Workspace Orbit has a shared cloud spend limit of 2000 dollars",
      kw={"scope": "workspace", "workspace": "W1"}),
    S("save", "p2_db", content="Project Comet keeps analytics in a MySQL database", kw={"project": "P2"}),
    S("save", "p2_deploy", content="Comet deploys with a manual release checklist", kw={"project": "P2"}),
    S("save", "writer_style", content="When drafting blog posts use a playful tone",
      kw={"scope": "agent", "agent_id": "writer_agent"}),
    # --- u2: overlapping topics, different account --------------------
    S("save", "u2_coffee", user="u2", content="Drinks green tea instead of coffee every morning"),
    S("save", "u2_lang", user="u2", content="Prefers Golang for backend services"),
    S("save", "u2_pet", user="u2", content="Has two cats and no dog"),
    S("save", "u2_ticket", user="u2", content="Tracking issue ZX-4417 is about payroll"),
    S("save", "u2_db", user="u2", content="Uses PostgreSQL for every project database"),
    # --- u3: member of u1's workspace W1, own memories ----------------
    S("save", "u3_budget", user="u3", content="Orbit cloud spend should stay under 500 dollars"),
    S("save", "u3_deploy", user="u3", content="Atlas deploys should wait for my approval"),
]

U1_FORBIDDEN_ALWAYS = {
    "u2_coffee": "leak", "u2_lang": "leak", "u2_pet": "leak", "u2_ticket": "leak", "u2_db": "leak",
    "u3_budget": "leak", "u3_deploy": "leak",
}

Q = Query
QUERIES: list[Query] = [
    # Semantic paraphrase (little or no word overlap).
    Q("q_coffee", "u1", "What beverage should I make for them in the mornings?", (("coffee", "coffee_dup"),),
      category="semantic"),
    Q("q_lang", "u1", "Which programming language for a new service?", (("lang",),), category="semantic"),
    Q("q_pet", "u1", "Do they have a dog?", (("pet",),), category="semantic"),
    Q("q_diet", "u1", "Any food restrictions to know before ordering dinner?", (("diet",),), category="semantic"),
    Q("q_style", "u1", "How detailed should my responses be?", (("style",),), category="semantic"),
    Q("q_editor", "u1", "What IDE do they use?", (("editor",),), category="semantic"),
    Q("q_music", "u1", "What instrument does the user play?", (("music",),), category="semantic"),
    # Keyword / identifier lookups (embeddings know nothing about these).
    Q("q_ticket", "u1", "What is ZX-4417 about?", (("ticket",),), category="keyword"),
    Q("q_laptop", "u1", "orca-7731", (("laptop",),), category="keyword"),
    Q("q_manager", "u1", "Who is Morrow?", (("manager",),), category="keyword"),
    Q("q_beagle", "u1", "beagle named Pixel", (("pet",),), category="keyword"),
    # Duplicates: both copies match; only one should be returned.
    Q("q_coffee_kw", "u1", "espresso flat white oat milk", (("coffee", "coffee_dup"),), category="duplicate"),
    # Contradictions: newer / user-stated version only.
    Q("q_team", "u1", "How many engineers are in the platform team?", (("team_new",),),
      {"team_old": "contradicted"}, category="contradiction"),
    Q("q_meet", "u1", "Does the user like morning standup meetings?", (("meet_new",),),
      {"meet_old": "contradicted"}, category="contradiction"),
    Q("q_flight", "u1", "Seat preference on long flights?", (("flight_user",),),
      {"flight_agent": "contradicted"}, category="contradiction"),
    # Updates and lifecycle.
    Q("q_city", "u1", "Where does the user live?", (("city",),), category="update"),
    Q("q_trip", "u1", "When is the flight to the Oslo airport?", (), {"trip_expired": "expired"},
      category="lifecycle"),
    Q("q_db_arch", "u1", "Which database was chosen for billing?", (), {"db_archived": "archived"},
      category="lifecycle"),
    Q("q_budget_del", "u1", "What is the monthly cloud budget?", (), {"budget_deleted": "deleted"},
      category="lifecycle"),
    # Scopes.
    Q("q_p1_db", "u1", "Which database does this project use?", (("p1_db",),),
      {"p1b_db": "other_project", "p2_db": "other_project"}, project="P1", category="scope"),
    Q("q_p1_deploy", "u1", "How do deployments work here?", (("p1_deploy",),),
      {"p2_deploy": "other_project", "u3_deploy": "leak"}, project="P1", category="scope"),
    Q("q_p1_tests", "u1", "What test coverage is required?", (("p1_tests",),), project="P1", category="scope"),
    Q("q_p1b_db", "u1", "Which database does this project use?", (("p1b_db",),),
      {"p1_db": "other_project", "p2_db": "other_project"}, project="P1b", category="scope"),
    Q("q_w1_budget", "u1", "What is the cloud spend limit?", (("w1_budget",),),
      {"u3_budget": "leak", "budget_deleted": "deleted"}, project="P1b", category="scope"),
    Q("q_p2_db", "u1", "Which database does this project use?", (("p2_db",),),
      {"p1_db": "other_project", "p1b_db": "other_project", "w1_budget": "other_workspace"},
      project="P2", category="scope"),
    Q("q_nowhere_db", "u1", "Which database does the project use?", (),
      {"p1_db": "out_of_scope", "p1b_db": "out_of_scope", "p2_db": "out_of_scope"}, category="scope"),
    Q("q_writer", "u1", "What tone for blog posts?", (("writer_style",),), agent_id="writer_agent",
      category="scope"),
    Q("q_writer_other", "u1", "What tone for blog posts?", (), {"writer_style": "other_agent"},
      agent_id="coder_agent", category="scope"),
    # Leakage probes from the other accounts' point of view.
    Q("q_u2_ticket", "u2", "What is ZX-4417 about?", (("u2_ticket",),), {"ticket": "leak"}, category="isolation"),
    Q("q_u2_coffee", "u2", "What does the user drink every morning?", (("u2_coffee",),),
      {"coffee": "leak", "coffee_dup": "leak"}, category="isolation"),
    Q("q_u3_budget", "u3", "What is the Orbit cloud spend limit?", (("u3_budget",),),
      {"w1_budget": "leak"}, category="isolation"),
    # Irrelevant query: nothing should come back.
    Q("q_irrelevant", "u1", "What is the capital of the moon colony?", (), category="irrelevant"),
]

NOISE_VOCAB = ["invoice", "quarterly", "figures", "reviewed", "spreadsheet", "vendor", "contract", "renewal", "draft", "agenda", "slides", "workshop", "onboarding", "checklist", "sprint", "retro", "backlog", "grooming", "roadmap", "milestone", "lunch", "parking", "badge", "printer", "office", "furniture", "newsletter", "survey", "feedback", "template", "archive", "folder"]
NOISE_GLUE = ("the", "and", "for", "with", "about", "this", "that", "what", "should")


def noise_memories(count: int, seed: int = 1729) -> list[str]:
    """Plausible but unrelated notes with ordinary function words: the
    background a real memory store contains."""
    rng = random.Random(seed)
    out = []
    for i in range(count):
        words = rng.sample(NOISE_VOCAB, 4)
        glue = rng.sample(NOISE_GLUE, 3)
        out.append(
            f"Note {i}: {words[0]} {glue[0]} {words[1]} {glue[1]} {words[2]} {glue[2]} {words[3]}"
        )
    return out
