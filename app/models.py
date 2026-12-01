import uuid

from django.conf import settings
from django.db import models
from django.db.models import CheckConstraint, Q, UniqueConstraint
from django.utils import timezone


class RuleType(models.TextChoices):
    BINARY = "BINARY"
    CERTIFICATE = "CERTIFICATE"
    SIGNINGID = "SIGNINGID"
    TEAMID = "TEAMID"
    CDHASH = "CDHASH"


class Policy(models.TextChoices):
    ALLOWLIST = "ALLOWLIST"
    ALLOWLIST_COMPILER = "ALLOWLIST_COMPILER"
    BLOCKLIST = "BLOCKLIST"
    SILENT_BLOCKLIST = "SILENT_BLOCKLIST"
    REMOVE = "REMOVE"
    CEL = "CEL"


class ClientMode(models.TextChoices):
    MONITOR = "MONITOR"
    LOCKDOWN = "LOCKDOWN"
    STANDALONE = "STANDALONE"


class SyncType(models.TextChoices):
    NORMAL = "NORMAL"
    CLEAN = "CLEAN"
    CLEAN_ALL = "CLEAN_ALL"
    CLEAN_STANDALONE = "CLEAN_STANDALONE"
    CLEAN_RULES = "CLEAN_RULES"
    CLEAN_FILE_ACCESS_RULES = "CLEAN_FILE_ACCESS_RULES"


CLEAN_SYNC_TYPES = {
    SyncType.CLEAN,
    SyncType.CLEAN_ALL,
    SyncType.CLEAN_STANDALONE,
    SyncType.CLEAN_RULES,
    SyncType.CLEAN_FILE_ACCESS_RULES,
}

# Every sync this server hands out is a clean one: the client drops the rules
# it holds and applies exactly what this sync delivers, so un-scoping or
# deleting a rule takes effect fleet-wide without the server having to track
# what each machine already has. CLEAN rather than CLEAN_ALL so transitive and
# standalone-approved rules survive, should either ever be enabled.
DEFAULT_SYNC_TYPE = SyncType.CLEAN

# Santa's sync client (SNTSyncType in SNTCommonEnums.h, identical in 2026.7 and
# main) only models NORMAL, CLEAN and CLEAN_ALL. Anything else in the SyncType
# enum is silently treated as NORMAL by the client and reported back as NORMAL
# at postflight, so the request could never clear. CLEAN_ALL is the only clean
# type worth queueing by hand, since CLEAN is what every sync already does.
REQUESTABLE_CLEAN_SYNC_TYPES = (SyncType.CLEAN_ALL,)


def normalize_sync_type(value):
    """Canonical upper-case form of a client-reported sync_type string.

    The protobuf enum carries deprecated lowercase aliases ("clean",
    "clean_all") alongside the canonical names, so compare case-insensitively.
    """
    return str(value or "").strip().upper()


class Audience(models.TextChoices):
    TEACHER = "teacher"
    SIXTH_GRADE = "sixth_grade", "6th Grade"
    MIDDLE_SCHOOL = "middle_school"
    UPPER_SCHOOL = "upper_school"


class Rule(models.Model):
    identifier = models.CharField(
        max_length=255,
        db_index=True,
        help_text=(
            "The value being matched. Format depends on Rule type: "
            "BINARY → 64-char SHA-256 of the file; "
            "CERTIFICATE → 64-char SHA-256 of the leaf signing certificate; "
            "TEAMID → 10-char Apple Developer Team ID (e.g. EQHXZ8M8AV); "
            "SIGNINGID → TeamID:bundle-id (e.g. EQHXZ8M8AV:com.google.Chrome), "
            "or platform:&lt;name&gt; for macOS-bundled binaries; "
            "CDHASH → 40-char hex code-directory hash from the signature."
        ),
    )
    rule_type = models.CharField(
        max_length=16,
        choices=RuleType.choices,
        help_text=(
            "How the identifier is interpreted. "
            "BINARY = exact file (very narrow). "
            "CERTIFICATE = anything signed by that cert. "
            "TEAMID = anything signed by that Apple Developer Team (survives cert rotation, broadest). "
            "SIGNINGID = a specific signed binary by its signing ID (narrower than TEAMID). "
            "CDHASH = a specific signed binary version (tightest signed-binary match)."
        ),
    )
    policy = models.CharField(
        max_length=24,
        choices=Policy.choices,
        help_text=(
            "What Santa does on match. "
            "ALLOWLIST = allow. "
            "ALLOWLIST_COMPILER = allow and treat outputs of this binary as locally allowed "
            "(needs transitive rules enabled; use sparingly). "
            "BLOCKLIST = deny and show the block dialog. "
            "SILENT_BLOCKLIST = deny with no dialog. "
            "REMOVE = delete any previously-synced rule with the same identifier and type. "
            "CEL = evaluate the CEL expression below at decision time."
        ),
    )
    custom_msg = models.CharField(
        max_length=512,
        blank=True,
        default="",
        help_text=(
            "Optional. Shown to the user in the block dialog when this rule fires. "
            "Overrides Santa's default block message. Used only for BLOCK_* policies."
        ),
    )
    custom_url = models.CharField(
        max_length=512,
        blank=True,
        default="",
        help_text=(
            "Optional. URL behind the \"Open\" button on the block dialog. "
            "Supports Santa placeholders like %file_sha%, %machine_id%, %username%."
        ),
    )
    notification_app_name = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text=(
            "Optional. When this rule un-blocks a previously-blocked app, Santa shows a "
            "\"now allowed\" notification using this name. Set it to the user-visible app name "
            "(e.g. \"Slack\")."
        ),
    )
    cel_expr = models.TextField(
        blank=True,
        default="",
        help_text=(
            "Required only when Policy = CEL. A Common Expression Language expression evaluated "
            "at execution time; must return ALLOWLIST/BLOCKLIST or a boolean. Leave blank for "
            "non-CEL policies."
        ),
    )
    applies_to_sixth_grade = models.BooleanField(
        default=False,
        help_text='Send this rule to machines whose machine_id starts with "6TH-".',
    )
    applies_to_middle_school = models.BooleanField(
        default=False,
        help_text='Send this rule to machines whose machine_id starts with "MS-".',
    )
    applies_to_upper_school = models.BooleanField(
        default=False,
        help_text=(
            'Send this rule to machines whose machine_id starts with "US-" (also the default '
            "audience for unrecognized machines)."
        ),
    )
    applies_to_teachers = models.BooleanField(
        default=False,
        help_text=(
            'Send this rule to machines whose machine_id contains "EMP". '
            "(At least one audience must be checked.)"
        ),
    )
    comment = models.TextField(
        blank=True,
        default="",
        help_text=(
            "Internal notes for admins (why this rule exists, ticket links, etc.). "
            "Never sent to Santa clients."
        ),
    )
    creation_time = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            UniqueConstraint(fields=["identifier", "rule_type"], name="uniq_identifier_type"),
            CheckConstraint(
                condition=(
                    Q(applies_to_sixth_grade=True)
                    | Q(applies_to_middle_school=True)
                    | Q(applies_to_upper_school=True)
                    | Q(applies_to_teachers=True)
                ),
                name="rule_has_audience",
            ),
        ]
        indexes = [
            models.Index(fields=["updated_at", "id"]),
            models.Index(fields=["applies_to_sixth_grade"]),
            models.Index(fields=["applies_to_middle_school"]),
            models.Index(fields=["applies_to_upper_school"]),
            models.Index(fields=["applies_to_teachers"]),
        ]
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.rule_type}:{self.policy}:{self.identifier[:40]}"


# Rule audience flag for each Audience value.
AUDIENCE_RULE_FIELDS = {
    Audience.SIXTH_GRADE: "applies_to_sixth_grade",
    Audience.MIDDLE_SCHOOL: "applies_to_middle_school",
    Audience.UPPER_SCHOOL: "applies_to_upper_school",
    Audience.TEACHER: "applies_to_teachers",
}


class Event(models.Model):
    machine_id = models.CharField(max_length=255, db_index=True)
    audience = models.CharField(max_length=16, choices=Audience.choices, db_index=True)

    file_sha256 = models.CharField(max_length=64, blank=True, default="", db_index=True)
    file_path = models.CharField(max_length=1024, blank=True, default="")
    file_name = models.CharField(max_length=512, blank=True, default="", db_index=True)
    decision = models.CharField(max_length=48, blank=True, default="", db_index=True)
    executing_user = models.CharField(max_length=128, blank=True, default="")
    execution_time = models.DateTimeField(null=True, blank=True, db_index=True)
    logged_in_users = models.JSONField(default=list, blank=True)
    current_sessions = models.JSONField(default=list, blank=True)

    file_bundle_id = models.CharField(max_length=255, blank=True, default="")
    file_bundle_name = models.CharField(max_length=255, blank=True, default="")
    file_bundle_path = models.CharField(max_length=1024, blank=True, default="")
    file_bundle_executable_rel_path = models.CharField(max_length=1024, blank=True, default="")
    file_bundle_version = models.CharField(max_length=64, blank=True, default="")
    file_bundle_version_string = models.CharField(max_length=64, blank=True, default="")
    file_bundle_hash = models.CharField(max_length=64, blank=True, default="")
    file_bundle_hash_millis = models.IntegerField(null=True, blank=True)
    file_bundle_binary_count = models.IntegerField(null=True, blank=True)

    pid = models.IntegerField(null=True, blank=True)
    ppid = models.IntegerField(null=True, blank=True)
    parent_name = models.CharField(max_length=255, blank=True, default="")

    signing_id = models.CharField(max_length=255, blank=True, default="", db_index=True)
    team_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    cdhash = models.CharField(max_length=64, blank=True, default="", db_index=True)

    quarantine_data_url = models.CharField(max_length=1024, blank=True, default="")
    quarantine_referer_url = models.CharField(max_length=1024, blank=True, default="")
    quarantine_timestamp = models.DateTimeField(null=True, blank=True)
    quarantine_agent_bundle_id = models.CharField(max_length=255, blank=True, default="")

    signing_chain = models.JSONField(default=list, blank=True)
    entitlement_info = models.JSONField(default=dict, blank=True)
    cs_flags = models.BigIntegerField(null=True, blank=True)
    signing_status = models.CharField(max_length=32, blank=True, default="")
    secure_signing_time = models.DateTimeField(null=True, blank=True)
    signing_time = models.DateTimeField(null=True, blank=True)
    static_rule = models.BooleanField(default=False)

    raw = models.JSONField(default=dict, blank=True)
    received_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-received_at"]
        indexes = [
            models.Index(fields=["machine_id", "received_at"]),
            models.Index(fields=["audience", "decision"]),
        ]

    def __str__(self):
        return f"{self.received_at:%Y-%m-%d %H:%M} {self.decision} {self.file_name}"


class AuxiliaryEvent(models.Model):
    KIND_AUDIT = "audit"
    KIND_FILE_ACCESS = "file_access"
    KIND_CHOICES = [(KIND_AUDIT, "audit"), (KIND_FILE_ACCESS, "file_access")]

    machine_id = models.CharField(max_length=255, db_index=True)
    audience = models.CharField(max_length=16, choices=Audience.choices, db_index=True)
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, db_index=True)
    payload = models.JSONField(default=dict)
    received_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-received_at"]


class Machine(models.Model):
    """Roster row, one per machine_id. Maintained by sync preflight/postflight.

    Identity fields cache the most recent values reported in preflight so the
    Machines tab can render without aggregating SyncSession on every request.
    """

    machine_id = models.CharField(max_length=255, unique=True)
    audience = models.CharField(max_length=16, choices=Audience.choices, db_index=True)

    machine_owner = models.CharField(max_length=255, blank=True, default="", db_index=True)
    primary_user = models.CharField(max_length=255, blank=True, default="")
    hostname = models.CharField(max_length=255, blank=True, default="")
    serial_num = models.CharField(max_length=128, blank=True, default="")
    os_version = models.CharField(max_length=64, blank=True, default="")
    os_build = models.CharField(max_length=64, blank=True, default="")
    model_identifier = models.CharField(max_length=128, blank=True, default="")
    santa_version = models.CharField(max_length=64, blank=True, default="")

    first_seen = models.DateTimeField(default=timezone.now)
    last_seen = models.DateTimeField(default=timezone.now, db_index=True)
    last_completed = models.DateTimeField(null=True, blank=True)
    sync_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-last_seen"]
        indexes = [
            models.Index(fields=["-last_seen"]),
            models.Index(fields=["-sync_count"]),
        ]

    @property
    def display_name(self):
        """Human-friendly label for this machine, best identity first.

        Used wherever a machine is shown to an operator (events list, event
        detail); falls back to the machine_id so the label is never empty.
        """
        return self.machine_owner or self.primary_user or self.hostname or self.machine_id

    def __str__(self):
        return self.display_name


class UnknownMachine(models.Model):
    machine_id = models.CharField(max_length=255, unique=True)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)
    hit_count = models.PositiveIntegerField(default=0)
    notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-last_seen"]

    def __str__(self):
        return self.machine_id


class SyncSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    machine_id = models.CharField(max_length=255, db_index=True)
    audience = models.CharField(max_length=16, choices=Audience.choices)
    sync_type = models.CharField(
        max_length=32, choices=SyncType.choices, default=DEFAULT_SYNC_TYPE
    )
    client_mode = models.CharField(max_length=16, choices=ClientMode.choices, default=ClientMode.MONITOR)
    batch_size = models.PositiveIntegerField(default=50)
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    # Set when a later preflight from the same machine supersedes this session.
    # Santa runs one sync at a time, so a new preflight means the previous sync
    # never reached postflight; without this, such rows read as "in flight"
    # forever on the machine page.
    abandoned_at = models.DateTimeField(null=True, blank=True)
    rules_sent = models.PositiveIntegerField(default=0)
    rules_received = models.PositiveIntegerField(default=0)
    rules_processed = models.PositiveIntegerField(default=0)
    postflight_sync_type = models.CharField(max_length=32, blank=True, default="")
    client_rules_hash = models.CharField(max_length=128, blank=True, default="")
    final_rules_hash = models.CharField(max_length=128, blank=True, default="")
    consumed_clean_flag = models.BooleanField(default=False)
    # pk of the CleanSyncFlag this session consumed, so postflight clears that
    # exact request and not one queued while the sync was in progress.
    consumed_clean_flag_pk = models.IntegerField(null=True, blank=True)
    # Why a consumed clean flag was left in place at postflight (empty when the
    # flag was cleared or none was consumed). Surfaced on the machine page.
    clean_flag_kept_reason = models.CharField(max_length=255, blank=True, default="")
    # Identity reported by the Santa client in preflight. machine_owner is the
    # configured Configuration Profile owner; primary_user is the logged-in user.
    machine_owner = models.CharField(max_length=255, blank=True, default="", db_index=True)
    primary_user = models.CharField(max_length=255, blank=True, default="")
    hostname = models.CharField(max_length=255, blank=True, default="")
    serial_num = models.CharField(max_length=128, blank=True, default="")
    os_version = models.CharField(max_length=64, blank=True, default="")
    os_build = models.CharField(max_length=64, blank=True, default="")
    model_identifier = models.CharField(max_length=128, blank=True, default="")
    santa_version = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["machine_id", "completed_at"]),
            # The machine page reads a machine's 50 most recent sessions. With
            # only single-column indexes, Postgres tends to walk started_at
            # backwards across the whole table filtering on machine_id, which
            # times out once the table is large. This index serves the query
            # directly: seek to the machine, read 50 entries, stop.
            models.Index(
                fields=["machine_id", "-started_at"],
                name="syncsession_machine_recent_idx",
            ),
            # The dashboard counts sessions that never reached postflight and
            # were never superseded. SyncSession grows by one row per machine
            # per sync forever, so without a partial index that count is a full
            # table scan; with one it reads an index holding only the handful of
            # rows that actually match.
            models.Index(
                fields=["-started_at"],
                condition=Q(completed_at__isnull=True, abandoned_at__isnull=True),
                name="syncsession_in_flight_idx",
            ),
        ]


class SyncCursor(models.Model):
    """A resume point in one session's rule download.

    A cursor is a *position*, not a one-shot ticket: Santa retries a failed
    request up to five times with the same cursor (see dataFromRequest in
    SNTSyncStage.mm — a connection dropped mid-body is reported alongside the
    200 and retried), so the same token must keep returning the same page.
    Cursors live until the session ends, and the token for a given position is
    allocated once, which is what makes a retry idempotent.
    """

    token = models.CharField(max_length=64, primary_key=True)
    session = models.ForeignKey(SyncSession, on_delete=models.CASCADE, related_name="cursors")
    # Position of the last rule handed out, in (updated_at, id) order.
    last_rule_pk = models.BigIntegerField(default=0)
    last_updated_at = models.DateTimeField(null=True, blank=True)
    # Rows already delivered before this page, so rules_sent stays a count of
    # distinct rules rather than a running total inflated by retries.
    sent_before = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            UniqueConstraint(fields=["session", "last_rule_pk"], name="uniq_cursor_position"),
        ]


class ServerSettings(models.Model):
    """Singleton row controlling cross-cutting server behavior. Use ServerSettings.get()."""

    SINGLETON_ID = 1

    id = models.PositiveIntegerField(primary_key=True, default=SINGLETON_ID, editable=False)
    default_client_mode = models.CharField(
        max_length=16,
        choices=ClientMode.choices,
        default=ClientMode.MONITOR,
        help_text=(
            "Fallback mode pushed to clients when neither a per-machine override nor "
            "an audience-level override applies. Per-machine overrides are set from "
            "each machine's detail page."
        ),
    )
    sixth_grade_client_mode = models.CharField(
        max_length=16,
        choices=ClientMode.choices,
        blank=True,
        default=ClientMode.MONITOR,
        help_text=(
            "Mode for 6TH-* machines. Starts at MONITOR because the 6th grade ruleset "
            "starts empty. Leave blank to fall back to the global default."
        ),
    )
    middle_school_client_mode = models.CharField(
        max_length=16,
        choices=ClientMode.choices,
        blank=True,
        default="",
        help_text="Mode for MS-* machines. Leave blank to fall back to the global default.",
    )
    upper_school_client_mode = models.CharField(
        max_length=16,
        choices=ClientMode.choices,
        blank=True,
        default="",
        help_text=(
            "Mode for US-* machines (and unrecognized machine IDs, which route to "
            "upper school). Leave blank to fall back to the global default."
        ),
    )
    teacher_client_mode = models.CharField(
        max_length=16,
        choices=ClientMode.choices,
        blank=True,
        default="",
        help_text="Mode for machines whose ID contains \"EMP\". Leave blank to fall back to the global default.",
    )
    monitor_only = models.BooleanField(
        default=False,
        help_text=(
            "Emergency switch. When on, sync forces MONITOR and ruledownload returns no rules — "
            "overrides both the global default and any per-machine settings."
        ),
    )
    allowed_path_regex = models.CharField(
        max_length=1024,
        blank=True,
        default=r"^/(?:System|usr/(?:bin|libexec|sbin))/",
        help_text=(
            "ICU regex. Executions from paths matching this pattern are allowed when no "
            "other rule matches. Emitted as <code>allowed_path_regex</code> in preflight "
            "responses. Leave blank to omit. Note: anything writable into these paths "
            "effectively bypasses Santa, so keep it tight."
        ),
    )
    # Event-upload switches, emitted on every preflight even when false.
    # Santa only overwrites a sync-state value when the key is present in the
    # response (the has_*() guards in SNTSyncPreflight.mm), and sync state takes
    # precedence over the configuration profile in SNTConfigurator. A key this
    # server omits therefore keeps whatever value the client last latched onto,
    # with no way for us to take it back — including a stale
    # DisableUnknownEventUpload that silently suppresses ALLOW_UNKNOWN forever.
    disable_unknown_event_upload = models.BooleanField(
        default=False,
        help_text=(
            "When on, clients stop uploading ALLOW_UNKNOWN events — unknown binaries "
            "allowed because the machine is in MONITOR mode. Normally leave off: those "
            "events are how new software gets noticed and turned into rules."
        ),
    )
    enable_all_event_upload = models.BooleanField(
        default=False,
        help_text=(
            "When on, clients upload every execution event, including ones already "
            "allowed by a rule. Useful for a short debugging window; expect a large "
            "jump in event volume."
        ),
    )

    # Block-dialog customization pushed via preflight. Per-rule custom_msg/custom_url
    # still wins when set on a matching Rule.
    event_detail_url = models.CharField(
        max_length=1024,
        blank=True,
        default="",
        help_text=(
            'URL template for the "Open Event" button in the block dialog. Supports Santa '
            "placeholders: <code>%machine_id%</code>, <code>%username%</code>, "
            "<code>%file_identifier%</code>, <code>%file_bundle_id%</code>, "
            "<code>%signing_id%</code>, <code>%team_id%</code>. Leave blank to hide the button."
        ),
    )
    event_detail_text = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text='Label for the "Open Event" button. Defaults to Santa\'s built-in text when blank.',
    )

    class Meta:
        verbose_name = "Server settings"
        verbose_name_plural = "Server settings"

    def save(self, *args, **kwargs):
        self.id = self.SINGLETON_ID
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        # Singleton cannot be deleted.
        return

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(id=cls.SINGLETON_ID)
        return obj

    def __str__(self):
        return "Server settings"


class MachinePolicy(models.Model):
    """Per-machine overrides applied at preflight. Currently only client_mode."""

    machine_id = models.CharField(max_length=255, unique=True)
    client_mode = models.CharField(
        max_length=16,
        choices=ClientMode.choices,
        blank=True,
        default="",
        help_text="Leave blank to use the global default.",
    )
    notes = models.CharField(max_length=255, blank=True, default="")
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["machine_id"]

    def __str__(self):
        return f"{self.machine_id} → {self.client_mode or 'default'}"


class CleanSyncFlag(models.Model):
    machine_id = models.CharField(max_length=255, unique=True)
    requested_sync_type = models.CharField(
        max_length=32,
        choices=[(t.value, t.label) for t in REQUESTABLE_CLEAN_SYNC_TYPES],
        default=SyncType.CLEAN_ALL,
        help_text=(
            "Every sync is already a CLEAN sync, which drops previously-synced "
            "rules. Queue CLEAN_ALL to also drop transitive and "
            "standalone-approved rules on the machine's next sync."
        ),
    )
    reason = models.CharField(max_length=255, blank=True, default="")
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    set_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-set_at"]
