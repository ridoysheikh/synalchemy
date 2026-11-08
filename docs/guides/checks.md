# Checks

SynAlchemy can point out common mistakes: a query that forgets the tenant filter, an N+1 loop, a `String` with no length, SQL built with an f-string. It checks in three places:

| When | How | Checks |
| --- | --- | --- |
| before you ship | `synalchemy check` (in CI) | models, source files, and with `--live` row level security in the database |
| while the app runs | `debug = true` in `synalchemy.toml` | every query and flush of a SynAlchemy session |
| when a model is imported | always | `__checking_rules__` names real columns |

Nothing runs at runtime unless `debug = true`.

## Tell SynAlchemy what a model needs

Some rules can't be guessed: which column holds the tenant, or whether deleted rows are hidden. A model states them in `__checking_rules__`:

```python
class Invoice(Model):
    __tablename__ = "invoices"
    __checking_rules__ = {
        "tenant": "org_id",           # every query filters on it; every row has one
        "soft_delete": "deleted_at",  # SELECTs must say whether they want deleted rows
        "max_rows": 500,              # SELECTs need a LIMIT up to 500, or a key lookup
        "rls": True,                  # `synalchemy check --live` verifies PostgreSQL RLS
        "ignore": ["naive-datetime"], # checks to skip for this model
    }
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("orgs.id"), index=True)
    deleted_at: Mapped[datetime | None]
```

| Key | Value | Meaning |
| --- | --- | --- |
| `tenant` | a column, or a list of columns | the rows belong to a tenant (org, team, account, …) |
| `tenant` | `None` | the table is shared by every tenant on purpose (plans, countries, …) |
| `soft_delete` | a column | rows are hidden by this column instead of deleted |
| `max_rows` | a number | the table is big; read it in pages |
| `rls` | `true` | PostgreSQL row level security protects the table |
| `ignore` | codes, names or groups | checks that don't apply to this model |

Column names are checked when the class is defined, so `"tenant": "orgid"` fails at import time. Either a column name or the mapped attribute name works.

Put the rules on a mixin to share them:

```python
class TenantScoped:
    __checking_rules__ = {"tenant": "org_id"}
    org_id: Mapped[int] = mapped_column(index=True)

class Invoice(TenantScoped, Model): ...
class Project(TenantScoped, Model): ...
```

A Core table uses `Table(..., info={"checking_rules": {"tenant": "org_id"}})`.

## `synalchemy check`

```bash
synalchemy check                 # models + source files; exits 1 on a warning
synalchemy check --live          # also connect and check row level security
synalchemy check app/ scripts/   # scan these instead of the default
synalchemy check --info          # also show info-level findings
synalchemy check --list          # every check
```

Source files come from `[checks] paths`, or else from the packages your `models` modules live in. Migrations are skipped.

## `debug = true`

```toml
debug = true                     # or DEBUG = true, or SYNALCHEMY_DEBUG=1
# debug = "${DEBUG:-false}"      # follow your app's own setting

[checks]
mode = "warn"                    # "raise" turns every problem into a CheckError
ignore = ["repeated-query"]
n_plus_one = 5                   # warn after this many lazy loads of one relationship
repeated = 10                    # warn after this many runs of one query in a session
paths = ["app"]                  # what `synalchemy check` scans
```

Each problem is a `CheckWarning` pointing at the line of your code that ran the query, async or sync. The first session also warns about what `synalchemy check` would report for your models.

In tests, make them fail:

```bash
pytest -W error::synalchemy.CheckWarning
```

or set `mode = "raise"`.

Debug mode costs a little on every query, so leave it off in production.

### Skip a check where it's intended

```python
# an admin report that reads every tenant
select(Invoice).execution_options(synalchemy_ignore=["tenant"])

# a background job that works across tenants
async with db.session(info={"synalchemy_ignore": ["tenant", "n-plus-one"]}) as session:
    ...
```

```python
q = text(f"SELECT * FROM {table}")  # synalchemy: ignore[SYN130]
```

Codes, names (`n-plus-one`) and groups (`tenant`, `rls`, `soft-delete`) work everywhere a check is named.

## The checks

### Models (`synalchemy check`)

| Code | Name | Finds |
| --- | --- | --- |
| SYN101 | `unbounded-string` | `String()` with no length. Any size of input is stored, and MySQL / SQL Server refuse it. Use `String(n)`, or `Text` when unbounded is intended |
| SYN102 | `unindexed-foreign-key` | a foreign key no index starts with: slow joins, and slow deletes in the parent |
| SYN103 | `float-money` | `price`, `amount`, `total`, … stored as `Float`. Use `Numeric` |
| SYN104 | `naive-datetime` (info) | `DateTime` without `timezone=True` |
| SYN110 | `nullable-tenant` | a tenant column that allows NULL |
| SYN111 | `unindexed-tenant` | no index starts with the tenant column, which every query filters on |
| SYN112 | `missing-tenant-rule` | a table has a column other models use as their tenant, but no `tenant` rule. Add one, or `"tenant": None` |
| SYN130 | `formatted-sql` | `text()`, `literal_column()` or `exec_driver_sql()` given SQL built with an f-string, `%`, `+` or `.format()` |

### Databases (`synalchemy check --live`, PostgreSQL)

For tables with `"rls": True`:

| Code | Name | Finds |
| --- | --- | --- |
| SYN120 | `rls-disabled` | row level security is off |
| SYN121 | `rls-not-forced` | RLS is on but not forced, so the table's owner (often the app's role) skips it |
| SYN122 | `rls-no-policy` | RLS is on with no policy, which hides every row |
| SYN123 | `rls-bypassed` | the app connects as a superuser or a role with `BYPASSRLS`, which skips RLS everywhere |
| SYN124 | `rls-unsupported` (info) | the table's database isn't PostgreSQL |

### Runtime (`debug = true`)

| Code | Name | Finds |
| --- | --- | --- |
| SYN201 | `tenant-filter-missing` | a SELECT, UPDATE or DELETE (including `session.get()`) that doesn't compare the tenant column with a value |
| SYN202 | `tenant-not-set` | a new row with no tenant (a default or a relationship that sets it counts) |
| SYN203 | `tenant-changed` | an update moves a row to another tenant |
| SYN210 | `n-plus-one` | one relationship lazy-loaded row by row |
| SYN211 | `repeated-query` | the same query (different parameters) run many times in one session, usually in a loop |
| SYN220 | `unbounded-select` | a SELECT on a `max_rows` table without a LIMIT up to it, a key lookup, or an aggregate |
| SYN221 | `soft-delete-filter-missing` | a SELECT on a `soft_delete` table that doesn't mention that column |
| SYN230 | `value-too-long` | a string longer than its column: PostgreSQL refuses it, MySQL may cut it, SQLite keeps it |
| SYN240 | `inline-sql-values` | the same raw SQL run with different inline values, so values are formatted into the string |
| SYN241 | `session-set` | `SET app.x = …` or `set_config(…, false)`: the value stays on the pooled connection and the next request sees it. Use `SET LOCAL` |

## How far it goes

The runtime checks read each statement before it runs. They find what's written, not what the app means:

- A tenant filter counts when the tenant column is compared with a value, a parameter or a subquery anywhere in the statement, or when `with_loader_criteria` covers the model. That includes criteria a `do_orm_execute` listener of your own adds. Scoping only through a join (`JOIN memberships ON … WHERE memberships.user_id = …`) isn't recognised; skip the check for those queries.
- Relationship loads (lazy, `selectinload`) aren't checked for tenants: they follow a parent row that was.
- Only sessions from `db.session()` / `db.sync_session()` are watched. `engine.connect()` is not.
- No check proves a query is safe. PostgreSQL RLS is what enforces isolation; these checks catch the code that forgets it.
