import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Bot,
  Check,
  CheckCircle2,
  ExternalLink,
  Info,
  PlugZap,
  QrCode,
  Radio,
  RotateCw,
  Save,
  Settings2,
  WifiOff,
  X,
} from "lucide-react";
import * as QRCode from "qrcode";
import { Badge } from "@nous-research/ui/ui/components/badge";
import { Button } from "@nous-research/ui/ui/components/button";
import { Card, CardContent } from "@nous-research/ui/ui/components/card";
import { Input } from "@nous-research/ui/ui/components/input";
import { Label } from "@nous-research/ui/ui/components/label";
import { Spinner } from "@nous-research/ui/ui/components/spinner";
import { Switch } from "@nous-research/ui/ui/components/switch";
import { Toast } from "@nous-research/ui/ui/components/toast";
import { useToast } from "@nous-research/ui/hooks/use-toast";
import { api } from "@/lib/api";
import type {
  CatalogMessagingPlatform,
  MessagingPlatform,
  MessagingPlatformEnvVar,
  MessagingPlatformUpdate,
  TelegramOnboardingStartResponse,
  WhatsAppOnboardingStartResponse,
} from "@/lib/api";
import {
  weixinOnboardingApi,
  type WeixinOnboardingStartResponse,
} from "@/lib/api-weixin";
import { useModalBehavior } from "@/hooks/useModalBehavior";
import { usePlatformsSignaturePoll } from "@/hooks/usePlatformsSignaturePoll";
import { AllowlistInput } from "@/components/AllowlistInput";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { usePageHeader } from "@/contexts/usePageHeader";
import { cn, themedBody } from "@/lib/utils";
import { errorMessage } from "@/lib/api-error";
import { useI18n, type Translations } from "@/i18n";
import { localeSection } from "@/i18n/section";
import { RelayLinkPanel } from "./ChannelsRelayLink";
import { AvailablePlatforms } from "./ChannelsCatalog";

type ChannelsStrings = NonNullable<Translations["channelsPage"]>;

// State → badge mapping. The backend emits a small, fixed vocabulary plus
// whatever the live gateway runtime reports (connected/disconnected/fatal).
const STATE_BADGE: Record<
  string,
  { tone: "success" | "warning" | "destructive" | "secondary" | "outline"; label: keyof ChannelsStrings }
> = {
  connected: { tone: "success", label: "stateConnected" },
  pending_restart: { tone: "warning", label: "statePendingRestart" },
  gateway_stopped: { tone: "warning", label: "stateGatewayStopped" },
  startup_failed: { tone: "destructive", label: "stateStartupFailed" },
  disconnected: { tone: "warning", label: "stateDisconnected" },
  not_configured: { tone: "outline", label: "stateNotConfigured" },
  disabled: { tone: "secondary", label: "stateDisabled" },
  fatal: { tone: "destructive", label: "stateFatal" },
};

function stateBadge(state: string, s: ChannelsStrings) {
  const badge = STATE_BADGE[state];
  return badge ? { tone: badge.tone, label: s[badge.label] } : { tone: "outline" as const, label: state };
}

function platformBadge(platform: MessagingPlatform, s: ChannelsStrings) {
  if (platform.relay_exclusive) return { tone: "secondary" as const, label: "Via Team Gateway" };
  if (platform.disabled_by_relay) return { tone: "secondary" as const, label: "Managed by Team Gateway" };
  return stateBadge(platform.state, s);
}

// The relay-exclusive rule turns this platform off on every gateway start (#141175):
// a plain "Disabled" plus a live toggle reads as a setting that will not save.
export function RelayManagedNote({ platform }: { platform: MessagingPlatform }) {
  // A platform the shared bot carries gets the link panel instead of this dead end.
  if (!platform.disabled_by_relay || platform.relay_exclusive) return null;
  return (
    <span id={`relay-note-${platform.id}`} className="text-xs text-muted-foreground">
      Team Gateway carries messaging on this deployment, so the gateway turns the direct{" "}
      {platform.name} connection off at every start. To run it alongside the relay, set{" "}
      <code className="font-mono">GATEWAY_RELAY_ALLOW_DIRECT_PLATFORMS=true</code> in the
      gateway's environment (a direct connection keeps the instance from scaling to zero and
      can deliver messages twice).
    </span>
  );
}

const TELEGRAM_USER_ID_RE = /^\d+$/;
const TELEGRAM_BOT_TOKEN_RE = /^\d+:[A-Za-z0-9_-]{30,}$/;
const SLACK_MEMBER_ID_RE = /^[UW][A-Z0-9]{2,}$/;
const SLACK_TOKEN_PREFIXES: Record<string, string> = {
  SLACK_BOT_TOKEN: "xoxb-",
  SLACK_APP_TOKEN: "xapp-",
};

function validateMessagingEnvField(
  field: MessagingPlatformEnvVar,
  value: string,
  s: ChannelsStrings,
): string | null {
  const trimmed = value.trim();
  if (!trimmed) return null;

  if (field.key === "TELEGRAM_BOT_TOKEN" && !TELEGRAM_BOT_TOKEN_RE.test(trimmed)) {
    return s.errTelegramToken;
  }

  if (field.key === "TELEGRAM_ALLOWED_USERS") {
    const invalid = trimmed
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean)
      .find((part) => !TELEGRAM_USER_ID_RE.test(part));
    if (invalid) {
      return s.errTelegramUserId.replace("{value}", invalid);
    }
  }

  const expectedPrefix = SLACK_TOKEN_PREFIXES[field.key];
  if (expectedPrefix && !trimmed.startsWith(expectedPrefix)) {
    return s.errTokenPrefix
      .replace("{field}", field.prompt || field.key)
      .replace("{prefix}", expectedPrefix);
  }

  if (field.key === "SLACK_ALLOWED_USERS") {
    // Mirror the gateway's parse (gateway/platforms/slack.py): drop empty
    // entries so a trailing/interior comma isn't rejected here. "*" is the
    // allow-all wildcard the gateway honors.
    const parts = trimmed
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean);
    const invalid = parts.find((part) => part !== "*" && !SLACK_MEMBER_ID_RE.test(part));
    if (invalid) {
      return s.errSlackMemberId.replace("{value}", invalid);
    }
  }

  return null;
}

function formatExpiry(expiresAt: string): string {
  const ms = Date.parse(expiresAt) - Date.now();
  if (!Number.isFinite(ms) || ms <= 0) return "expired";
  const seconds = Math.ceil(ms / 1000);
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return `${minutes}:${rest.toString().padStart(2, "0")}`;
}

function isTerminalTelegramOnboardingError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /\b410\b/.test(message) && /\b(expired|claimed|gone)\b/i.test(message);
}

function isTerminalWhatsAppOnboardingError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /\b410\b/.test(message) && /\b(expired|gone)\b/i.test(message);
}

function isTerminalWeixinOnboardingError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return (
    (/\b410\b/.test(message) && /\b(expired|gone)\b/i.test(message)) ||
    /\b404\b/.test(message)
  );
}

function normalizeWhatsAppMode(mode: unknown): "bot" | "self-chat" | null {
  return mode === "bot" || mode === "self-chat" ? mode : null;
}

/** Display text for a formatExpiry() result; "expired" is a sentinel the badges compare against. */
function expiryLabel(expiresIn: string, s: ChannelsStrings): string {
  return expiresIn === "expired" ? s.expired : expiresIn;
}

export default function ChannelsPage() {
  const { t } = useI18n();
  const s = localeSection(t, "channelsPage");
  const [platforms, setPlatforms] = useState<MessagingPlatform[]>([]);
  const [available, setAvailable] = useState<CatalogMessagingPlatform[]>([]);
  const [listSignature, setListSignature] = useState<string | null>(null);
  const [envPath, setEnvPath] = useState("~/.hermes/.env");
  const [gatewayStartCommand, setGatewayStartCommand] = useState(
    "hermes gateway start",
  );
  const [loading, setLoading] = useState(true);
  const { toast, showToast } = useToast();
  const { setEnd } = usePageHeader();

  // Config modal state
  const [editing, setEditing] = useState<MessagingPlatform | null>(null);
  // Read after an await (a catalog install), where the render's `editing` is stale.
  const editingRef = useRef<MessagingPlatform | null>(null);
  useEffect(() => {
    editingRef.current = editing;
  }, [editing]);
  const [draftEnv, setDraftEnv] = useState<Record<string, string>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const closeEdit = useCallback(() => {
    setEditing(null);
    setFieldErrors({});
  }, []);
  const editModalRef = useModalBehavior({ open: editing !== null, onClose: closeEdit });

  // Per-card busy + restart-needed tracking
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [restartNeeded, setRestartNeeded] = useState(false);
  // Channels whose latest save the running gateway could not apply; a later save it applied for the
  // same channel takes it off, so the banner never outlives the reason for it.
  const [restartFor, setRestartFor] = useState<ReadonlySet<string>>(() => new Set());
  const settleRestart = (id: string, live: boolean) =>
    setRestartFor((prev) => {
      const next = new Set(prev);
      if (live) next.delete(id);
      else next.add(id);
      return next;
    });
  const [restarting, setRestarting] = useState(false);

  const gatewayRunning = platforms.length > 0 && platforms[0].gateway_running;

  // Resolves to the fresh platform list (undefined when the load failed).
  const load = useCallback(() => {
    return api
      .getMessagingPlatforms()
      .then((res) => {
        setPlatforms(res.platforms);
        setAvailable(res.available ?? []);
        setListSignature(res.signature ?? null);
        setEnvPath(res.env_path || "~/.hermes/.env");
        setGatewayStartCommand(res.gateway_start_command || "hermes gateway start");
        return res.platforms;
      })
      .catch((e) => {
        showToast(s.loadFailed.replace("{error}", errorMessage(e)), "error");
        return undefined;
      });
    // `s` only words the error toast; refetching on a locale switch is not wanted.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showToast]);

  useEffect(() => {
    load().finally(() => setLoading(false));
  }, [load]);
  usePlatformsSignaturePoll(listSignature, load);

  const openConfig = (platform: MessagingPlatform) => {
    const initial: Record<string, string> = {};
    platform.env_vars.forEach((v) => {
      // Allowlists open with their saved entries (they are IDs, not secrets).
      initial[v.key] = v.is_list ? v.value || "" : "";
    });
    setDraftEnv(initial);
    setFieldErrors({});
    setEditing(platform);
  };

  // A catalog install registered these platform ids: open the first one's credential form, unless the
  // user opened another form while it ran (its unsaved input wins; the new card is listed either way).
  const handleCatalogInstalled = async (platformIds: string[]) => {
    const fresh = await load();
    const added = fresh?.find((p) => p.id === platformIds[0]);
    if (added && !editingRef.current) openConfig(added);
  };

  const handleSave = async () => {
    if (!editing) return;
    // Only send fields the user actually filled in — leaving a field blank
    // preserves the existing value rather than clobbering it.
    const env: Record<string, string> = {};
    const clearEnv: string[] = [];
    editing.env_vars.forEach((field) => {
      const v = (draftEnv[field.key] || "").trim();
      if (field.is_list) {
        // Allowlists are prefilled, so an unchanged one is not an edit and an emptied one is a clear.
        if (v === (field.value || "")) return;
        if (v) env[field.key] = v;
        else if (field.is_set) clearEnv.push(field.key);
      } else if (v) {
        env[field.key] = v;
      }
    });
    if (Object.keys(env).length === 0 && clearEnv.length === 0) {
      showToast(s.nothingToSave, "error");
      return;
    }
    const missing = editing.env_vars.filter(
      (v) => v.required && !v.is_set && !env[v.key],
    );
    if (missing.length > 0) {
      showToast(s.fieldRequired.replace("{field}", missing[0].prompt || missing[0].key), "error");
      return;
    }
    const nextFieldErrors: Record<string, string> = {};
    editing.env_vars.forEach((field) => {
      const message = validateMessagingEnvField(field, draftEnv[field.key] || "", s);
      if (message) nextFieldErrors[field.key] = message;
    });
    if (Object.keys(nextFieldErrors).length > 0) {
      setFieldErrors(nextFieldErrors);
      showToast(s.fixFields, "error");
      return;
    }
    setSaving(true);
    try {
      const body: MessagingPlatformUpdate = {
        env,
        enabled: true,
        ...(clearEnv.length ? { clear_env: clearEnv } : {}),
      };
      const result = await api.updateMessagingPlatform(editing.id, body);
      const live = result.live ? result.live.applied : Boolean(result.hot_served);
      const reason = result.live?.applied === false ? result.live.detail : undefined;
      // Enabled without its credentials: the gateway's verdict is "needs setup", never "restart".
      const needsSetup = result.live?.state === "not_configured";
      showToast(
        needsSetup
          ? `${s.savedNeedsSetup.replace("{name}", editing.name)}${result.live?.detail ? ` (${result.live.detail})` : ""}`
          : live
            ? s.savedHot.replace("{name}", editing.name)
            : `${s.saved.replace("{name}", editing.name)}${reason ? ` (${reason})` : ""}`,
        "success",
      );
      settleRestart(editing.id, live);
      setEditing(null);
      await load();
      if (live) setTimeout(() => void load(), 4000);
    } catch (e) {
      showToast(s.saveFailed.replace("{error}", errorMessage(e)), "error");
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (platform: MessagingPlatform) => {
    const next = !platform.enabled;
    setTogglingId(platform.id);
    try {
      const result = await api.updateMessagingPlatform(platform.id, { enabled: next });
      const live = result.live ? result.live.applied : Boolean(result.hot_served);
      setPlatforms((prev) =>
        prev.map((p) =>
          p.id === platform.id
            ? {
                ...p,
                enabled: next,
                state: !next
                  ? "disabled"
                  : result.live?.state === "not_configured"
                    ? "not_configured"
                    : live
                      ? "connecting"
                      : "pending_restart",
              }
            : p,
        ),
      );
      settleRestart(platform.id, live);
      if (live) setTimeout(() => void load(), 4000);
    } catch (e) {
      showToast(s.toggleFailed.replace("{error}", errorMessage(e)), "error");
    } finally {
      setTogglingId(null);
    }
  };

  const handleTest = async (platform: MessagingPlatform) => {
    setTestingId(platform.id);
    try {
      const res = await api.testMessagingPlatform(platform.id);
      showToast(`${platform.name}: ${res.message}`, res.ok ? "success" : "error");
    } catch (e) {
      showToast(s.testFailed.replace("{error}", errorMessage(e)), "error");
    } finally {
      setTestingId(null);
    }
  };

  const handleRestart = async () => {
    setRestarting(true);
    try {
      await api.restartGateway();
      showToast(s.gatewayRestarting, "success");
      setRestartNeeded(false);
      setRestartFor(new Set());
      // Give the gateway a moment to come up, then refresh status.
      setTimeout(() => void load(), 4000);
    } catch (e) {
      showToast(s.restartFailed.replace("{error}", errorMessage(e)), "error");
    } finally {
      setRestarting(false);
    }
  };

  useLayoutEffect(() => {
    setEnd(
      <Button
        className="uppercase"
        size="sm"
        onClick={handleRestart}
        disabled={restarting}
        prefix={restarting ? <Spinner /> : <RotateCw className="h-4 w-4" />}
      >
        {restarting ? s.restarting : s.restartGateway}
      </Button>,
    );
    return () => setEnd(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [setEnd, restarting, t]);

  const configured = useMemo(
    () => platforms.filter((p) => p.configured).length,
    [platforms],
  );

  if (loading) {
    return (
      <div className="flex items-center justify-center py-24">
        <Spinner className="text-2xl text-primary" />
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <Toast toast={toast} />

      {/* Restart banner */}
      {(restartNeeded || restartFor.size > 0) && (
        <Card className="border-warning/50">
          <CardContent className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-2 text-sm">
              <AlertTriangle className="h-4 w-4 shrink-0 text-warning" />
              <span>{s.restartBanner}</span>
            </div>
            <Button
              size="sm"
              className="uppercase shrink-0"
              onClick={handleRestart}
              disabled={restarting}
              prefix={restarting ? <Spinner /> : <RotateCw className="h-4 w-4" />}
            >
              {restarting ? s.restarting : s.restartNow}
            </Button>
          </CardContent>
        </Card>
      )}

      {!gatewayRunning && !restartNeeded && restartFor.size === 0 && (
        <Card className="border-border">
          <CardContent className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
            <WifiOff className="h-4 w-4 shrink-0" />
            <span>
              {s.gatewayNotRunningBefore}
              <code className="font-courier">{gatewayStartCommand}</code>
              {s.gatewayNotRunningAfter}
            </span>
          </CardContent>
        </Card>
      )}

      <p className="text-xs text-muted-foreground">
        {s.summaryBefore
          .replace("{configured}", String(configured))
          .replace("{total}", String(platforms.length))}
        <code className="font-courier">{envPath}</code>
        {s.summaryAfter}
      </p>

      {/* Config modal */}
      {editing && (
        <div
          ref={editModalRef}
          className={cn(
            "fixed inset-0 z-[100] flex min-h-dvh items-start justify-center overflow-y-auto bg-background/85 px-4",
            "pb-[calc(1rem+env(safe-area-inset-bottom))] pt-[calc(1rem+env(safe-area-inset-top))]",
            "sm:items-center sm:p-4",
          )}
          onClick={(e) => e.target === e.currentTarget && setEditing(null)}
          role="dialog"
          aria-modal="true"
          aria-labelledby="channel-config-title"
        >
          <div
            className={cn(
              themedBody,
              "relative flex max-h-[calc(100dvh-2rem)] w-full max-w-lg flex-col border border-border bg-card shadow-2xl sm:max-h-[90dvh]",
            )}
          >
            <Button
              ghost
              size="icon"
              onClick={() => setEditing(null)}
              className="absolute right-2 top-2 text-muted-foreground hover:text-foreground"
              aria-label={s.close}
            >
              <X />
            </Button>

            <header className="p-5 pb-3 border-b border-border">
              <h2
                id="channel-config-title"
                className="font-mondwest text-display text-base tracking-wider"
              >
                {editing.id === "telegram"
                  ? s.telegramOwnBotTitle
                  : s.configureTitle.replace("{name}", editing.name)}
              </h2>
              {editing.docs_url && (
                <a
                  href={editing.docs_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="mt-1 inline-flex items-center gap-1 text-xs text-primary hover:underline"
                >
                  {editing.id === "telegram" ? s.botfatherGuide : s.setupGuide}
                  <ExternalLink className="h-3 w-3" />
                </a>
              )}
            </header>

            <div className="grid gap-4 overflow-y-auto overscroll-contain p-4 sm:p-5">
              {editing.id === "telegram" && (
                <div className="grid gap-3 text-sm text-muted-foreground">
                  <p>{s.telegramManualIntro}</p>
                  <ol className="grid list-decimal gap-1.5 pl-5">
                    <li>
                      {s.telegramStepOpen}
                      <span className="text-foreground">@BotFather</span>
                      {s.telegramStepSend}
                      <code className="mx-1 font-courier text-xs">/newbot</code>
                      {s.telegramStepFollow}
                    </li>
                    <li>{s.telegramStepCopyToken}</li>
                    <li>
                      {s.telegramStepMessage}
                      <span className="text-foreground">@userinfobot</span>
                      {s.telegramStepFindId}
                    </li>
                  </ol>
                  <div className="flex flex-wrap gap-x-4 gap-y-2 text-xs">
                    <a
                      href="https://t.me/BotFather"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 text-primary hover:underline"
                    >
                      {s.openBotFather} <ExternalLink className="h-3 w-3" />
                    </a>
                    <a
                      href="https://t.me/userinfobot"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 text-primary hover:underline"
                    >
                      {s.findMyUserId} <ExternalLink className="h-3 w-3" />
                    </a>
                  </div>
                  <p className="text-xs">{s.telegramBlankAllowlistHint}</p>
                </div>
              )}
              <p className="text-xs text-muted-foreground">
                {editing.description}
              </p>
              {editing.env_vars.map((field: MessagingPlatformEnvVar) => (
                <div className="grid gap-1.5" key={field.key}>
                  <div className="flex items-center gap-1.5">
                    <Label htmlFor={`field-${field.key}`}>
                      {field.prompt || field.key}
                      {field.required ? " *" : ""}
                    </Label>
                    {field.help && (
                      <span
                        aria-label={field.help}
                        className="inline-flex text-muted-foreground hover:text-foreground"
                        role="img"
                        title={field.help}
                      >
                        <Info className="h-3.5 w-3.5" />
                      </span>
                    )}
                  </div>
                  {field.description && (
                    <span className="text-xs text-muted-foreground">
                      {field.description}
                    </span>
                  )}
                  {field.is_list ? (
                    <AllowlistInput
                      id={`field-${field.key}`}
                      label={field.prompt || field.key}
                      value={draftEnv[field.key] ?? ""}
                      invalid={Boolean(fieldErrors[field.key])}
                      onChange={(nextValue) => {
                        setDraftEnv((prev) => ({ ...prev, [field.key]: nextValue }));
                        setFieldErrors((prev) => {
                          if (!prev[field.key]) return prev;
                          const next = { ...prev };
                          delete next[field.key];
                          return next;
                        });
                      }}
                    />
                  ) : (
                  <Input
                    id={`field-${field.key}`}
                    type={field.is_password ? "password" : "text"}
                    className="text-base leading-6 sm:text-xs sm:leading-4"
                    placeholder={
                      field.is_set
                        ? field.redacted_value || s.secretSetPlaceholder
                        : field.key
                    }
                    value={draftEnv[field.key] ?? ""}
                    aria-invalid={Boolean(fieldErrors[field.key])}
                    onChange={(e) => {
                      const nextValue = e.target.value;
                      setDraftEnv((prev) => ({ ...prev, [field.key]: nextValue }));
                      setFieldErrors((prev) => {
                        if (!prev[field.key]) return prev;
                        const next = { ...prev };
                        delete next[field.key];
                        return next;
                      });
                    }}
                  />
                  )}
                  {fieldErrors[field.key] && (
                    <span className="text-xs text-destructive">
                      {fieldErrors[field.key]}
                    </span>
                  )}
                </div>
              ))}

              <div className="flex flex-col-reverse gap-2 pt-1 sm:flex-row sm:justify-end">
                <Button
                  ghost
                  size="sm"
                  className="w-full sm:w-auto"
                  onClick={() => setEditing(null)}
                >
                  {s.cancel}
                </Button>
                <Button
                  className="w-full uppercase sm:w-auto"
                  size="sm"
                  onClick={handleSave}
                  disabled={saving}
                  prefix={saving ? <Spinner /> : undefined}
                >
                  {saving ? s.saving : s.saveEnable}
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Platform list */}
      <div className="grid gap-3">
        {platforms.map((platform) => {
          // Under an exclusive relay the direct bot never runs: setup is the shared-bot link below.
          const viaRelay = Boolean(platform.relay_exclusive);
          const badge = platformBadge(platform, s);
          const busy = togglingId === platform.id;
          const StateIcon =
            platform.state === "connected"
              ? CheckCircle2
              : platform.state === "fatal" || platform.state === "startup_failed"
                ? AlertTriangle
                : Radio;
          return (
            <Card key={platform.id} className="border-border">
              <CardContent className="flex flex-col gap-4 p-4">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  <div className="flex items-start gap-3 min-w-0">
                    <StateIcon
                      className={cn(
                        "h-5 w-5 shrink-0 mt-0.5",
                        platform.state === "connected"
                          ? "text-success"
                          : platform.state === "fatal" ||
                              platform.state === "startup_failed"
                            ? "text-destructive"
                            : "text-muted-foreground",
                      )}
                    />
                    <div className="flex flex-col gap-0.5 min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="font-mondwest normal-case text-sm font-medium">
                          {platform.name}
                        </span>
                        <Badge tone={badge.tone}>{badge.label}</Badge>
                      </div>
                      <span className="text-xs text-muted-foreground">
                        {platform.description}
                      </span>
                      <RelayManagedNote platform={platform} />
                      {platform.error_message && (
                        <span className="text-xs text-destructive">
                          {platform.error_message}
                        </span>
                      )}
                      {platform.ingress_url && (
                        <span className="text-xs text-muted-foreground break-all">
                          {s.callbackUrl}{" "}
                          <code className="font-mono">{platform.ingress_url}</code>
                        </span>
                      )}
                    </div>
                  </div>

                  {!viaRelay && (
                  <div className="flex items-center gap-2 shrink-0 self-start sm:self-center">
                    <div className="flex items-center gap-1.5">
                      {busy ? (
                        <Spinner className="text-sm" />
                      ) : (
                        <Switch
                          checked={platform.enabled}
                          onCheckedChange={() => void handleToggle(platform)}
                          aria-label={s.enableAria.replace("{name}", platform.name)}
                          disabled={platform.disabled_by_relay}
                          aria-describedby={
                            platform.disabled_by_relay ? `relay-note-${platform.id}` : undefined
                          }
                        />
                      )}
                    </div>
                    <Button
                      ghost
                      size="sm"
                      onClick={() => handleTest(platform)}
                      disabled={testingId === platform.id}
                      prefix={
                        testingId === platform.id ? (
                          <Spinner />
                        ) : (
                          <PlugZap className="h-4 w-4" />
                        )
                      }
                    >
                      {s.test}
                    </Button>
                    {platform.id !== "telegram" && (
                      <Button
                        size="sm"
                        className="uppercase"
                        onClick={() => openConfig(platform)}
                        prefix={<Settings2 className="h-4 w-4" />}
                      >
                        {s.configure}
                      </Button>
                    )}
                  </div>
                  )}
                </div>
                {platform.relay_fronted && (
                  <RelayLinkPanel platform={platform} showToast={showToast} />
                )}
                {platform.id === "telegram" && !viaRelay && (
                  <TelegramOnboardingPanel
                    onManualSetup={() => openConfig(platform)}
                    onChanged={load}
                    onRestartNeeded={() => setRestartNeeded(true)}
                    platform={platform}
                    setRestartNeeded={setRestartNeeded}
                    showToast={showToast}
                  />
                )}
                {platform.id === "whatsapp" && !viaRelay && (
                  <WhatsAppOnboardingPanel
                    onChanged={load}
                    onRestartNeeded={() => setRestartNeeded(true)}
                    platform={platform}
                    setRestartNeeded={setRestartNeeded}
                    showToast={showToast}
                  />
                )}
                {platform.id === "weixin" && (
                  <WeixinOnboardingPanel
                    onChanged={load}
                    onRestartNeeded={() => setRestartNeeded(true)}
                    platform={platform}
                    setRestartNeeded={setRestartNeeded}
                    showToast={showToast}
                  />
                )}
              </CardContent>
            </Card>
          );
        })}
      </div>

      <AvailablePlatforms
        rows={available}
        onInstalled={handleCatalogInstalled}
        showToast={showToast}
      />
    </div>
  );
}

export function WhatsAppOnboardingPanel({
  onChanged,
  onRestartNeeded,
  platform,
  setRestartNeeded,
  showToast,
}: {
  onChanged: () => Promise<unknown>;
  onRestartNeeded: () => void;
  platform: MessagingPlatform;
  setRestartNeeded: (needed: boolean) => void;
  showToast: (message: string, type: "success" | "error") => void;
}) {
  const { t } = useI18n();
  // Memoized: the polling effects below depend on it and must not restart every render.
  const s = useMemo(() => localeSection(t, "channelsPage"), [t]);
  const configuredMode = useMemo(
    () => normalizeWhatsAppMode(platform.whatsapp_setup?.mode),
    [platform.whatsapp_setup?.mode],
  );
  const [setup, setSetup] = useState<WhatsAppOnboardingStartResponse | null>(
    null,
  );
  const [qrDataUrl, setQrDataUrl] = useState("");
  const [phase, setPhase] = useState<
    "idle" | "starting" | "waiting" | "connected" | "applying"
  >("idle");
  const [mode, setMode] = useState<"bot" | "self-chat">(
    configuredMode ?? "bot",
  );
  const [allowedUsers, setAllowedUsers] = useState("");
  const [confirmRepair, setConfirmRepair] = useState(false);
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);

  useEffect(() => {
    if (!setup && phase === "idle" && configuredMode) {
      setMode(configuredMode);
    }
  }, [configuredMode, phase, setup]);

  const updateQr = useCallback(async (payload?: string | null) => {
    if (!payload) return;
    const dataUrl = await QRCode.toDataURL(payload, {
      errorCorrectionLevel: "M",
      margin: 3,
      width: 240,
    });
    setQrDataUrl(dataUrl);
  }, []);

  useEffect(() => {
    if (!setup || phase !== "waiting") return;
    let cancelled = false;
    let timeout: ReturnType<typeof setTimeout> | null = null;

    const poll = async () => {
      try {
        const status = await api.getWhatsAppOnboardingStatus(setup.pairing_id);
        if (cancelled) return;
        setSetup(status);
        if (status.qr_payload && status.qr_payload !== setup.qr_payload) {
          await updateQr(status.qr_payload);
        }
        if (cancelled) return;
        if (status.status === "connected") {
          setPhase("connected");
          setError("");
          return;
        }
        if (status.status === "error") {
          setError(status.error || s.whatsappSetupFailed);
          setSetup(null);
          setQrDataUrl("");
          setPhase("idle");
          return;
        }
        setError("");
        timeout = setTimeout(poll, 1500);
      } catch (pollError) {
        if (cancelled) return;
        const expiresAt = Date.parse(setup.expires_at);
        const expired =
          Number.isFinite(expiresAt) && Date.now() >= expiresAt;
        if (isTerminalWhatsAppOnboardingError(pollError) || expired) {
          setSetup(null);
          setQrDataUrl("");
          setPhase("idle");
          setError(s.whatsappExpired);
          return;
        }
        setError(s.whatsappStillWaiting.replace("{error}", String(pollError)));
        timeout = setTimeout(poll, 2000);
      }
    };

    timeout = setTimeout(poll, 1000);
    return () => {
      cancelled = true;
      if (timeout) clearTimeout(timeout);
    };
  }, [phase, setup, updateQr, s]);

  useEffect(() => {
    if (!setup) return;
    const timer = setInterval(() => setTick((value) => value + 1), 1000);
    return () => clearInterval(timer);
  }, [setup]);

  const resetSetup = () => {
    setSetup(null);
    setQrDataUrl("");
    setPhase("idle");
    setError("");
  };

  const start = async (resetSession = false) => {
    setConfirmRepair(false);
    setSetup(null);
    setPhase("starting");
    setError("");
    setQrDataUrl("");
    try {
      const res = await api.startWhatsAppOnboarding({
        mode,
        allowed_users: allowedUsers,
        reset_session: resetSession,
      });
      setSetup(res);
      if (res.qr_payload) {
        await updateQr(res.qr_payload);
      }
      if (res.status === "error") {
        setError(res.error || s.whatsappSetupFailed);
        setSetup(null);
        setPhase("idle");
      } else {
        setPhase(res.status === "connected" ? "connected" : "waiting");
      }
    } catch (startError) {
      setPhase("idle");
      setError(String(startError));
    }
  };

  const cancel = async () => {
    if (setup) {
      try {
        await api.cancelWhatsAppOnboarding(setup.pairing_id);
      } catch {
        /* local cleanup still wins */
      }
    }
    resetSetup();
  };

  const watchRestartOutcome = async () => {
    for (let i = 0; i < 20; i++) {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      try {
        const st = await api.getActionStatus("gateway-restart", 5);
        if (st.running) continue;
        if (st.exit_code !== 0 && st.exit_code !== null) {
          onRestartNeeded();
          showToast(
            s.gatewayRestartFailedExit.replace("{code}", String(st.exit_code)),
            "error",
          );
        }
        return;
      } catch {
        // transient fetch error; keep polling
      }
    }
  };

  const apply = async () => {
    if (!setup) return;
    setPhase("applying");
    setError("");
    try {
      const result = await api.applyWhatsAppOnboarding(setup.pairing_id, {
        mode,
        allowed_users: allowedUsers,
      });
      resetSetup();
      if (result.restart_started) {
        showToast(s.whatsappSavedRestarting, "success");
        setRestartNeeded(false);
        setTimeout(() => void onChanged(), 4000);
        void watchRestartOutcome();
      } else {
        onRestartNeeded();
        const detail = result.restart_error ? `: ${result.restart_error}` : "";
        showToast(s.whatsappSavedRestartFailed.replace("{detail}", detail), "error");
      }
      await onChanged();
    } catch (applyError) {
      setPhase("connected");
      setError(String(applyError));
    }
  };

  const expiresIn = useMemo(
    () => (setup ? formatExpiry(setup.expires_at) : ""),
    // tick keeps the memo fresh without recalculating on every render branch.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [setup, tick],
  );
  const setupStatusLabel =
    setup?.status === "installing"
      ? s.statusPreparing
      : setup?.status === "starting"
        ? s.statusStarting
        : s.statusWaiting;
  const setupHelp =
    phase === "connected" || phase === "applying"
      ? s.whatsappHelpLinked
      : setup?.status === "installing"
        ? s.whatsappHelpInstalling
        : setup?.status === "starting"
          ? s.whatsappHelpStarting
          : s.whatsappHelpScan;
  const linkedAccountLabel = setup?.account_phone
    ? `+${setup.account_phone}`
    : setup?.account_name || setup?.account_id || "";
  const linkedAccountDetail =
    setup?.account_phone || setup?.account_id
      ? s.whatsappAccountDetailKnown
      : s.whatsappAccountDetailUnknown;
  const linkedAccountChatUrl = setup?.account_phone
    ? `https://wa.me/${setup.account_phone}`
    : "";
  const messageInstruction =
    mode === "self-chat"
      ? s.whatsappMessageSelfChat
      : s.whatsappMessageBot;
  const hasSavedAllowedUsers = Boolean(platform.whatsapp_setup?.allowed_users_set);
  const pairingInstruction =
    mode === "self-chat" && !allowedUsers.trim()
      ? hasSavedAllowedUsers
        ? s.whatsappKeepAllowlist
        : s.whatsappSelfChatAuto
      : !allowedUsers.trim() && hasSavedAllowedUsers
        ? s.whatsappKeepAllowlist
        : s.whatsappPairingCode;
  const pairingBusy = ["starting", "waiting", "applying"].includes(phase);

  return (
    <div className="rounded-sm border border-border bg-background/35 p-4">
      <div className="grid gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            className="uppercase"
            onClick={() => void start()}
            disabled={pairingBusy}
            prefix={phase === "starting" ? <Spinner /> : <QrCode className="h-4 w-4" />}
          >
            {phase === "starting" ? s.starting : s.pairWithQr}
          </Button>
          <Button
            size="sm"
            outlined
            onClick={() => setConfirmRepair(true)}
            disabled={pairingBusy}
          >
            Re-pair with QR
          </Button>
          {platform.configured && (
            <span className="text-xs text-muted-foreground">
              {s.whatsappExisting}
            </span>
          )}
        </div>

        <ConfirmDialog
          open={confirmRepair}
          title="Replace the saved WhatsApp link?"
          description="Use this if WhatsApp logged out or removed this linked device. Disable WhatsApp and restart the gateway first. The old session will be kept in a private backup. Scan the new QR from Linked Devices on your phone, then Save and restart to enable WhatsApp again."
          confirmLabel="Back up and re-pair"
          destructive
          onCancel={() => setConfirmRepair(false)}
          onConfirm={() => void start(true)}
        />

        <div className="flex flex-col gap-3 lg:flex-row lg:items-end">
          <div className="grid gap-1.5">
            <span className="text-xs uppercase tracking-[0.12em] text-muted-foreground">
              {s.mode}
            </span>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                outlined={mode !== "bot"}
                onClick={() => setMode("bot")}
                disabled={phase === "waiting" || phase === "applying"}
              >
                {s.modeBot}
              </Button>
              <Button
                size="sm"
                outlined={mode !== "self-chat"}
                onClick={() => setMode("self-chat")}
                disabled={phase === "waiting" || phase === "applying"}
              >
                {s.modeSelfChat}
              </Button>
            </div>
          </div>
          <div className="grid min-w-0 flex-1 gap-1.5">
            <Label htmlFor="whatsapp-allowed-users">{s.whatsappAllowedNumbers}</Label>
            <Input
              id="whatsapp-allowed-users"
              value={allowedUsers}
              onChange={(event) => setAllowedUsers(event.target.value)}
              disabled={phase === "waiting" || phase === "applying"}
              placeholder="15551234567,15557654321"
            />
          </div>
        </div>

        {error && (
          <div className="border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
            {error}
          </div>
        )}

        {setup && (
          <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_260px]">
            <div className="grid gap-3">
              <div className="flex flex-wrap items-center gap-2">
                {phase === "connected" || phase === "applying" ? (
                  <Badge tone="success">{s.stateConnected}</Badge>
                ) : (
                  <Badge tone="warning">{setupStatusLabel}</Badge>
                )}
                <Badge tone={expiresIn === "expired" ? "destructive" : "outline"}>
                  {expiryLabel(expiresIn, s)}
                </Badge>
              </div>

              <div className="text-sm text-muted-foreground">{setupHelp}</div>

              {phase === "waiting" && (
                <div className="text-xs text-muted-foreground">
                  {s.whatsappUnknownDmHint}
                </div>
              )}

              {(phase === "connected" || phase === "applying") && (
                <div className="grid gap-3">
                  <div className="border border-border bg-background/45 p-3 text-sm">
                    <div className="font-medium">
                      {linkedAccountLabel
                        ? s.linkedAs.replace("{account}", linkedAccountLabel)
                        : s.whatsappDeviceLinked}
                    </div>
                    <div className="mt-1 text-muted-foreground">{linkedAccountDetail}</div>
                    <ol className="mt-3 list-decimal space-y-1 pl-5 text-muted-foreground">
                      <li>{s.stepSaveRestart}</li>
                      <li>{messageInstruction}</li>
                      <li>{pairingInstruction}</li>
                    </ol>
                    {linkedAccountChatUrl && (
                      <a
                        className="mt-3 inline-flex items-center gap-1 text-sm text-primary underline-offset-4 hover:underline"
                        href={linkedAccountChatUrl}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {s.openChatLink}
                        <ExternalLink className="h-3.5 w-3.5" />
                      </a>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      className="uppercase"
                      onClick={() => void apply()}
                      disabled={phase === "applying"}
                      prefix={phase === "applying" ? <Spinner /> : <Save className="h-4 w-4" />}
                    >
                      {phase === "applying" ? s.saving : s.saveAndRestart}
                    </Button>
                    <Button size="sm" ghost onClick={() => void cancel()}>
                      {s.cancel}
                    </Button>
                  </div>
                </div>
              )}
            </div>

            <div className="flex flex-col items-center justify-center gap-3">
              {qrDataUrl ? (
                <img
                  src={qrDataUrl}
                  alt={s.whatsappQrAlt}
                  className="h-60 w-60 bg-white p-2"
                />
              ) : phase === "connected" || phase === "applying" ? (
                <div className="flex h-60 w-60 flex-col items-center justify-center gap-2 border border-border bg-background/50 p-4 text-center">
                  <Badge tone="success">{s.linked}</Badge>
                  <div className="text-sm text-muted-foreground">
                    {linkedAccountLabel || s.whatsappExistingSession}
                  </div>
                </div>
              ) : (
                <div className="flex h-60 w-60 flex-col items-center justify-center gap-3 border border-border bg-background/50 p-4 text-center">
                  <Spinner className="text-2xl" />
                  <div className="text-xs text-muted-foreground">
                    {s.whatsappWaitingQr}
                  </div>
                </div>
              )}
              {phase === "waiting" && (
                <span className="text-center text-xs text-muted-foreground">
                  {s.whatsappScanHint}
                </span>
              )}
              <Button size="sm" ghost onClick={() => void cancel()}>
                {s.cancel}
              </Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

type WeixinOnboardingPhase = "idle" | "starting" | "waiting" | "connected" | "applying";

interface WeixinOnboardingPanelProps {
  onChanged: () => Promise<unknown>;
  onRestartNeeded: () => void;
  platform: MessagingPlatform;
  setRestartNeeded: (needed: boolean) => void;
  showToast: (message: string, type: "success" | "error") => void;
}

interface WeixinSetupDetailsProps {
  setup: WeixinOnboardingStartResponse;
  phase: WeixinOnboardingPhase;
  expiresIn: string;
  qrDataUrl: string;
  s: ChannelsStrings;
  onApply: () => Promise<void>;
  onCancel: () => Promise<void>;
}

function WeixinSetupDetails({
  setup,
  phase,
  expiresIn,
  qrDataUrl,
  s,
  onApply,
  onCancel,
}: WeixinSetupDetailsProps) {
  const scanned = setup.scan_state === "scaned";
  const setupHelp =
    phase === "connected" || phase === "applying"
      ? s.weixinHelpLinked
      : scanned
        ? s.weixinHelpScanned
        : s.weixinHelpScan;

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_260px]">
      <div className="grid gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {phase === "connected" || phase === "applying" ? (
            <Badge tone="success">{s.confirmed}</Badge>
          ) : scanned ? (
            <Badge tone="warning">{s.scanned}</Badge>
          ) : (
            <Badge tone="warning">{s.waitingForScan}</Badge>
          )}
          <Badge tone={expiresIn === "expired" ? "destructive" : "outline"}>
            {expiryLabel(expiresIn, s)}
          </Badge>
        </div>

        <div className="text-sm text-muted-foreground">{setupHelp}</div>

        {(phase === "connected" || phase === "applying") && (
          <>
            {setup.account_id && (
              <div className="text-xs text-muted-foreground">
                {s.linkedAccount}{" "}
                <span className="font-mono">{setup.account_id}</span>
              </div>
            )}
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                className="uppercase"
                onClick={() => void onApply()}
                disabled={phase === "applying"}
                prefix={
                  phase === "applying" ? (
                    <Spinner />
                  ) : (
                    <Save className="h-4 w-4" />
                  )
                }
              >
                {phase === "applying" ? s.saving : s.saveAndRestartShort}
              </Button>
            </div>
          </>
        )}
      </div>

      <div className="flex flex-col items-center gap-3">
        {qrDataUrl ? (
          <div className="flex flex-col items-center gap-2">
            <img
              alt={s.weixinQrAlt}
              className="h-60 w-60 border border-border bg-white p-2"
              src={qrDataUrl}
            />
          </div>
        ) : (
          <div className="flex h-60 w-60 flex-col items-center justify-center gap-3 border border-border bg-background/50 p-4 text-center">
            <Spinner className="text-2xl" />
            <div className="text-xs text-muted-foreground">
              {s.weixinWaitingQr}
            </div>
          </div>
        )}
        {phase === "waiting" && (
          <span className="text-center text-xs text-muted-foreground">
            {s.weixinScanHint}
          </span>
        )}
        <Button size="sm" ghost onClick={() => void onCancel()}>
          {s.cancel}
        </Button>
      </div>
    </div>
  );
}

function WeixinOnboardingPanel({
  onChanged,
  onRestartNeeded,
  platform,
  setRestartNeeded,
  showToast,
}: WeixinOnboardingPanelProps) {
  const { t } = useI18n();
  // Memoized: the polling effects below depend on it and must not restart every render.
  const s = useMemo(() => localeSection(t, "channelsPage"), [t]);
  const [setup, setSetup] = useState<WeixinOnboardingStartResponse | null>(null);
  const [qrDataUrl, setQrDataUrl] = useState("");
  const [phase, setPhase] = useState<WeixinOnboardingPhase>("idle");
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);

  const updateQr = useCallback(async (payload?: string | null) => {
    if (!payload) return;
    const dataUrl = await QRCode.toDataURL(payload, {
      errorCorrectionLevel: "M",
      margin: 3,
      width: 240,
    });
    setQrDataUrl(dataUrl);
  }, []);

  // Poll status while waiting for the scan/confirm to land.
  useEffect(() => {
    if (!setup || phase !== "waiting") return;
    let cancelled = false;
    let timeout: ReturnType<typeof setTimeout> | null = null;

    const poll = async () => {
      try {
        const status = await weixinOnboardingApi.status(setup.pairing_id);
        if (cancelled) return;
        setSetup(status);
        if (status.qr_payload && status.qr_payload !== setup.qr_payload) {
          // QR was refreshed server-side after expiry — re-render it.
          await updateQr(status.qr_payload);
        }
        if (cancelled) return;
        if (status.status === "connected") {
          setPhase("connected");
          setError("");
          return;
        }
        if (status.status === "error") {
          setError(status.error || s.weixinSetupFailed);
          setSetup(null);
          setQrDataUrl("");
          setPhase("idle");
          return;
        }
        setError("");
        timeout = setTimeout(poll, 1500);
      } catch (pollError) {
        if (cancelled) return;
        const expiresAt = Date.parse(setup.expires_at);
        const expired = Number.isFinite(expiresAt) && Date.now() >= expiresAt;
        if (isTerminalWeixinOnboardingError(pollError) || expired) {
          setSetup(null);
          setQrDataUrl("");
          setPhase("idle");
          setError(s.weixinExpired);
          return;
        }
        setError(s.weixinStillWaiting.replace("{error}", String(pollError)));
        timeout = setTimeout(poll, 2000);
      }
    };

    timeout = setTimeout(poll, 1000);
    return () => {
      cancelled = true;
      if (timeout) clearTimeout(timeout);
    };
  }, [phase, setup, updateQr, s]);

  useEffect(() => {
    if (!setup) return;
    const timer = setInterval(() => setTick((value) => value + 1), 1000);
    return () => clearInterval(timer);
  }, [setup]);

  const resetSetup = () => {
    setSetup(null);
    setQrDataUrl("");
    setPhase("idle");
    setError("");
  };

  const start = async () => {
    setPhase("starting");
    setError("");
    setQrDataUrl("");
    try {
      const res = await weixinOnboardingApi.start();
      setSetup(res);
      if (res.qr_payload) {
        await updateQr(res.qr_payload);
      }
      if (res.status === "error") {
        setError(res.error || s.weixinSetupFailed);
        setSetup(null);
        setPhase("idle");
      } else {
        setPhase(res.status === "connected" ? "connected" : "waiting");
      }
    } catch (startError) {
      setPhase("idle");
      setError(String(startError));
    }
  };

  const cancel = async () => {
    if (setup) {
      try {
        await weixinOnboardingApi.cancel(setup.pairing_id);
      } catch {
        /* local cleanup still wins */
      }
    }
    resetSetup();
  };

  const watchRestartOutcome = async () => {
    for (let i = 0; i < 20; i++) {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      try {
        const st = await api.getActionStatus("gateway-restart", 5);
        if (st.running) continue;
        if (st.exit_code !== 0 && st.exit_code !== null) {
          onRestartNeeded();
          showToast(
            s.gatewayRestartFailedExit.replace("{code}", String(st.exit_code)),
            "error",
          );
        }
        return;
      } catch {
        // transient fetch error; keep polling
      }
    }
  };

  const apply = async () => {
    if (!setup) return;
    setPhase("applying");
    setError("");
    try {
      const result = await weixinOnboardingApi.apply(setup.pairing_id);
      resetSetup();
      if (result.restart_started) {
        showToast(s.weixinSavedRestarting, "success");
        setRestartNeeded(false);
        setTimeout(() => void onChanged(), 4000);
        void watchRestartOutcome();
      } else {
        onRestartNeeded();
        const detail = result.restart_error ? `: ${result.restart_error}` : "";
        showToast(s.weixinSavedRestartFailed.replace("{detail}", detail), "error");
      }
      await onChanged();
    } catch (applyError) {
      setPhase("connected");
      setError(String(applyError));
    }
  };

  const expiresIn = useMemo(
    () => (setup ? formatExpiry(setup.expires_at) : ""),
    // tick keeps the memo fresh without recalculating on every render branch.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [setup, tick],
  );
  const alreadyLinked = Boolean(platform.weixin_setup?.account_set);

  return (
    <div className="rounded-sm border border-border bg-background/35 p-4">
      <div className="grid gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            className="uppercase"
            onClick={() => void start()}
            disabled={
              phase === "starting" || phase === "waiting" || phase === "applying"
            }
            prefix={
              phase === "starting" ? <Spinner /> : <QrCode className="h-4 w-4" />
            }
          >
            {phase === "starting" ? s.starting : s.logInWithQr}
          </Button>
          {alreadyLinked && (
            <span className="text-xs text-muted-foreground">
              {s.weixinAlreadyLinked}
            </span>
          )}
        </div>

        {error && (
          <div className="border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
            {error}
          </div>
        )}

        {setup && (
          <WeixinSetupDetails
            setup={setup}
            phase={phase}
            expiresIn={expiresIn}
            qrDataUrl={qrDataUrl}
            s={s}
            onApply={apply}
            onCancel={cancel}
          />
        )}
      </div>
    </div>
  );
}

function TelegramOnboardingPanel({
  onManualSetup,
  onChanged,
  onRestartNeeded,
  platform,
  setRestartNeeded,
  showToast,
}: {
  onManualSetup: () => void;
  onChanged: () => Promise<unknown>;
  onRestartNeeded: () => void;
  platform: MessagingPlatform;
  setRestartNeeded: (needed: boolean) => void;
  showToast: (message: string, type: "success" | "error") => void;
}) {
  const { t } = useI18n();
  // Memoized: the polling effects below depend on it and must not restart every render.
  const s = useMemo(() => localeSection(t, "channelsPage"), [t]);
  const [setup, setSetup] = useState<TelegramOnboardingStartResponse | null>(
    null,
  );
  const [qrDataUrl, setQrDataUrl] = useState("");
  const [phase, setPhase] = useState<
    "idle" | "starting" | "waiting" | "ready" | "applying"
  >("idle");
  const [botUsername, setBotUsername] = useState<string | null>(null);
  const [allowedIds, setAllowedIds] = useState<string[]>([]);
  const [detectedOwnerId, setDetectedOwnerId] = useState<string | null>(null);
  const [newAllowedId, setNewAllowedId] = useState("");
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);

  useEffect(() => {
    if (!setup || phase !== "waiting") return;
    let cancelled = false;
    let timeout: ReturnType<typeof setTimeout> | null = null;

    const poll = async () => {
      try {
        const status = await api.getTelegramOnboardingStatus(setup.pairing_id);
        if (cancelled) return;
        if (status.status === "ready") {
          setPhase("ready");
          setBotUsername(status.bot_username ?? null);
          setError("");
          if (
            status.owner_user_id &&
            TELEGRAM_USER_ID_RE.test(status.owner_user_id)
          ) {
            setDetectedOwnerId(status.owner_user_id);
            setAllowedIds([status.owner_user_id]);
          }
          return;
        }
        setError("");
        timeout = setTimeout(poll, 2000);
      } catch (pollError) {
        if (cancelled) return;

        const expiresAt = Date.parse(setup.expires_at);
        const expired =
          Number.isFinite(expiresAt) && Date.now() >= expiresAt;
        if (isTerminalTelegramOnboardingError(pollError) || expired) {
          setSetup(null);
          setQrDataUrl("");
          setPhase("idle");
          setError(s.telegramExpired);
          return;
        }

        setError(s.telegramStillWaiting.replace("{error}", String(pollError)));
        timeout = setTimeout(poll, 2000);
      }
    };

    timeout = setTimeout(poll, 1200);
    return () => {
      cancelled = true;
      if (timeout) clearTimeout(timeout);
    };
  }, [phase, setup, s]);

  useEffect(() => {
    if (!setup) return;
    const timer = setInterval(() => setTick((value) => value + 1), 1000);
    return () => clearInterval(timer);
  }, [setup]);

  const resetSetup = () => {
    setSetup(null);
    setQrDataUrl("");
    setPhase("idle");
    setBotUsername(null);
    setAllowedIds([]);
    setDetectedOwnerId(null);
    setNewAllowedId("");
    setError("");
  };

  const start = async () => {
    setPhase("starting");
    setError("");
    setBotUsername(null);
    setAllowedIds([]);
    setDetectedOwnerId(null);
    setNewAllowedId("");
    try {
      const res = await api.startTelegramOnboarding({ bot_name: "Hermes Agent" });
      const dataUrl = await QRCode.toDataURL(res.qr_payload, {
        errorCorrectionLevel: "M",
        margin: 1,
        width: 224,
      });
      setSetup(res);
      setQrDataUrl(dataUrl);
      setPhase("waiting");
    } catch (startError) {
      setPhase("idle");
      setError(String(startError));
    }
  };

  const cancel = async () => {
    if (setup) {
      try {
        await api.cancelTelegramOnboarding(setup.pairing_id);
      } catch {
        /* local cleanup still wins */
      }
    }
    resetSetup();
  };

  const addAllowedId = () => {
    const trimmed = newAllowedId.trim();
    if (!TELEGRAM_USER_ID_RE.test(trimmed)) {
      setError(s.telegramIdsNumeric);
      return;
    }
    setError("");
    setAllowedIds((ids) => (ids.includes(trimmed) ? ids : [...ids, trimmed]));
    setNewAllowedId("");
  };

  // restart_started only means the `hermes gateway restart` child spawned —
  // not that the restart will succeed (e.g. systemd linger missing, service
  // manager failure). Poll the action status briefly and surface a non-zero
  // exit via the manual-restart banner. Note: in no-service installs the
  // child becomes the foreground gateway and never exits, so "still running
  // when the window closes" counts as success.
  const watchRestartOutcome = async () => {
    for (let i = 0; i < 20; i++) {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      try {
        const st = await api.getActionStatus("gateway-restart", 5);
        if (st.running) continue;
        if (st.exit_code !== 0 && st.exit_code !== null) {
          onRestartNeeded();
          showToast(
            s.gatewayRestartFailedExit.replace("{code}", String(st.exit_code)),
            "error",
          );
        }
        return;
      } catch {
        // transient fetch error; keep polling
      }
    }
  };

  const apply = async () => {
    if (!setup) return;
    if (allowedIds.length === 0) {
      setError(s.telegramAddAllowedId);
      return;
    }
    setPhase("applying");
    setError("");
    try {
      const result = await api.applyTelegramOnboarding(setup.pairing_id, {
        allowed_user_ids: allowedIds,
      });
      resetSetup();
      if (result.restart_started) {
        showToast(s.telegramSavedRestarting, "success");
        setRestartNeeded(false);
        setTimeout(() => void onChanged(), 4000);
        void watchRestartOutcome();
      } else if (result.restart_started === undefined && result.needs_restart) {
        try {
          await api.restartGateway();
          showToast(s.telegramSavedRestarting, "success");
          setRestartNeeded(false);
          setTimeout(() => void onChanged(), 4000);
        } catch (restartError) {
          onRestartNeeded();
          showToast(s.telegramSavedRestartFailed.replace("{detail}", `: ${restartError}`), "error");
        }
      } else {
        onRestartNeeded();
        const detail = result.restart_error ? `: ${result.restart_error}` : "";
        showToast(s.telegramSavedRestartFailed.replace("{detail}", detail), "error");
      }
      await onChanged();
    } catch (applyError) {
      setPhase("ready");
      setError(String(applyError));
    }
  };

  const expiresIn = useMemo(
    () => (setup ? formatExpiry(setup.expires_at) : ""),
    // tick keeps the memo fresh without recalculating on every render branch.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [setup, tick],
  );

  return (
    <div className="rounded-sm border border-border bg-background/35 p-4">
      <div className="grid gap-1">
        <span className="font-mondwest text-sm text-foreground">
          {s.telegramChooseTitle}
        </span>
        <span className="text-xs text-muted-foreground">
          {s.telegramChooseDesc}
        </span>
      </div>

      <div className="mt-4 grid gap-4 sm:grid-cols-2 sm:divide-x sm:divide-border">
        <div className="grid content-start gap-3 sm:pr-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium uppercase text-foreground">
              {s.quickSetup}
            </span>
            <Badge tone="success">{s.recommended}</Badge>
          </div>
          <p className="text-xs text-muted-foreground">
            {s.telegramQuickDesc}
          </p>
          <Button
            size="sm"
            className="w-fit uppercase"
            onClick={() => void start()}
            disabled={phase !== "idle"}
            prefix={phase === "starting" ? <Spinner /> : <QrCode className="h-4 w-4" />}
          >
            {phase === "starting" ? s.starting : s.createWithQr}
          </Button>
        </div>

        <div className="grid content-start gap-3 border-t border-border pt-4 sm:border-t-0 sm:pl-4 sm:pt-0">
          <span className="text-xs font-medium uppercase text-foreground">
            {s.useOwnBot}
          </span>
          <p className="text-xs text-muted-foreground">
            {s.telegramOwnBotDesc}
          </p>
          <Button
            size="sm"
            outlined
            className="w-fit uppercase"
            onClick={onManualSetup}
            disabled={phase !== "idle"}
            prefix={<Bot className="h-4 w-4" />}
          >
            {s.manualSetup}
          </Button>
        </div>
      </div>

      {platform.configured && (
        <div className="mt-4 border-t border-border pt-3 text-xs text-muted-foreground">
          {s.telegramConfigured}
        </div>
      )}

      {phase !== "idle" && (
        <div className="mt-4 border-t border-border pt-4">
          <span className="text-xs text-muted-foreground">
            {s.finishOrCancel}
          </span>
        </div>
      )}

      {error && (
        <div className="mt-3 border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {error}
        </div>
      )}

      {setup && qrDataUrl && (
        <div className="mt-4 grid gap-4 lg:grid-cols-[minmax(0,1fr)_260px]">
          <div className="grid gap-3">
            {(phase === "ready" || phase === "applying") && (
              <div className="grid gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone="success">{s.ready}</Badge>
                  {botUsername && (
                    <span className="font-courier text-sm text-muted-foreground">
                      @{botUsername}
                    </span>
                  )}
                </div>

                <div className="grid gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs uppercase tracking-[0.12em] text-muted-foreground">
                      {s.allowedUsers}
                    </span>
                    {detectedOwnerId && allowedIds.includes(detectedOwnerId) && (
                      <Badge tone="success">{s.ownerDetected}</Badge>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {allowedIds.map((id) => (
                      <button
                        key={id}
                        type="button"
                        className="inline-flex items-center gap-1 border border-border px-2 py-1 font-courier text-xs text-foreground hover:border-destructive/50"
                        onClick={() =>
                          setAllowedIds((ids) =>
                            ids.filter((existing) => existing !== id),
                          )
                        }
                      >
                        {id}
                        <X className="h-3 w-3" />
                      </button>
                    ))}
                    {allowedIds.length === 0 && (
                      <span className="text-sm text-muted-foreground">
                        {s.telegramAddAtLeastOne}
                      </span>
                    )}
                  </div>
                </div>

                <div className="flex flex-col gap-2 sm:flex-row">
                  <Input
                    value={newAllowedId}
                    onChange={(event) => setNewAllowedId(event.target.value)}
                    placeholder={s.telegramUserIdPlaceholder}
                    className="font-courier"
                  />
                  <Button size="sm" outlined onClick={addAllowedId} prefix={<Check />}>
                    {s.add}
                  </Button>
                </div>

                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    className="uppercase"
                    onClick={() => void apply()}
                    disabled={phase === "applying"}
                    prefix={phase === "applying" ? <Spinner /> : <Save className="h-4 w-4" />}
                  >
                    {phase === "applying" ? s.saving : s.saveAndRestart}
                  </Button>
                  <Button size="sm" ghost onClick={() => void cancel()}>
                    {s.cancel}
                  </Button>
                </div>
              </div>
            )}
          </div>

          <div className="flex flex-col items-center justify-center gap-3">
            <img
              src={qrDataUrl}
              alt={s.telegramQrAlt}
              className="h-56 w-56 bg-white p-2"
            />
            <div className="flex flex-wrap items-center justify-center gap-2 text-sm">
              <Badge tone={expiresIn === "expired" ? "destructive" : "outline"}>
                {expiryLabel(expiresIn, s)}
              </Badge>
              {phase === "waiting" && <Badge tone="warning">{s.statusWaiting}</Badge>}
            </div>
            <div className="flex flex-wrap justify-center gap-2">
              <a
                href={setup.deep_link}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-8 items-center gap-1 border border-border px-3 text-xs uppercase text-foreground hover:border-foreground/40"
              >
                <ExternalLink className="h-4 w-4" />
                {s.openTelegram}
              </a>
              <Button size="sm" ghost onClick={() => void cancel()}>
                {s.cancel}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
