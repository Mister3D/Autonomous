use crate::api::{self, PairStart, PendingItem};
use crate::autostart;
use crate::config::{self, Config, McpServer};
use crate::tunnel::{self, Command, Status};
use crate::update::{self, CheckResult};
use eframe::egui;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

/// Notify prefs + inbox queue readable from the tunnel bridge (egui may be frozen while SW_HIDE).
struct LiveNotify {
    badge: AtomicBool,
    toast: AtomicBool,
    sound: AtomicBool,
    persist: AtomicBool,
    attention: AtomicBool,
    instance_url: Mutex<String>,
    /// Alerts already toasted by the bridge; merged into `local_inbox` on the next egui frame.
    queued: Mutex<Vec<InboxItem>>,
}

impl LiveNotify {
    fn new(config: &Config) -> Arc<Self> {
        let live = Arc::new(Self {
            badge: AtomicBool::new(config.notify_badge),
            toast: AtomicBool::new(config.notify_toast),
            sound: AtomicBool::new(config.notify_sound),
            persist: AtomicBool::new(config.persistent_notifications),
            attention: AtomicBool::new(false),
            instance_url: Mutex::new(config.instance_url.clone()),
            queued: Mutex::new(Vec::new()),
        });
        live
    }

    fn sync_from(&self, config: &Config) {
        self.badge.store(config.notify_badge, Ordering::Relaxed);
        self.toast.store(config.notify_toast, Ordering::Relaxed);
        self.sound.store(config.notify_sound, Ordering::Relaxed);
        self.persist
            .store(config.persistent_notifications, Ordering::Relaxed);
        if let Ok(mut url) = self.instance_url.lock() {
            *url = config.instance_url.clone();
        }
    }

    fn take_queued(&self) -> Vec<InboxItem> {
        self.queued
            .lock()
            .map(|mut q| std::mem::take(&mut *q))
            .unwrap_or_default()
    }
}

struct Texts {
    title: &'static str,
    url: &'static str,
    name: &'static str,
    next: &'static str,
    code_hint: &'static str,
    waiting: &'static str,
    mcp: &'static str,
    add: &'static str,
    save: &'static str,
    forget: &'static str,
    open: &'static str,
    quit: &'static str,
    connected: &'static str,
    disconnected: &'static str,
    kicker: &'static str,
    url_lead: &'static str,
    name_required: &'static str,
    mcp_name: &'static str,
    mcp_cmd: &'static str,
    mcp_args: &'static str,
    remove: &'static str,
    mcp_empty: &'static str,
    steps: [&'static str; 3],
    notify_title: &'static str,
    notify_badge: &'static str,
    notify_toast: &'static str,
    notify_sound: &'static str,
    notify_test: &'static str,
    notify_test_title: &'static str,
    notify_test_body: &'static str,
    notify_off: &'static str,
    notify_persist: &'static str,
    notify_persist_help: &'static str,
    launch_at_login: &'static str,
    launch_at_login_help: &'static str,
    update_title: &'static str,
    update_checking: &'static str,
    update_current: &'static str,
    update_ready: &'static str,
    update_latest: &'static str,
    update_building: &'static str,
    update_installing: &'static str,
    update_btn_check: &'static str,
    update_btn_install: &'static str,
    update_dev: &'static str,
    update_offline: &'static str,
    update_server_older: &'static str,
    toast_open: &'static str,
    toast_dismiss: &'static str,
    pending_title: &'static str,
    pending_empty: &'static str,
    pending_open: &'static str,
    kind_approval: &'static str,
    kind_clarify: &'static str,
    kind_vault: &'static str,
    kind_desk: &'static str,
    kind_delete: &'static str,
    kind_notify: &'static str,
}

fn texts() -> Texts {
    let fr = sys_locale().starts_with("fr");
    if fr {
        Texts {
            title: "Compagnon Autonomous",
            url: "URL de l'instance",
            name: "Nom de cet ordinateur",
            next: "Suivant",
            code_hint: "Dans Autonomous : Réglages → Compagnons → Autoriser ce code.",
            waiting: "En attente de l'autorisation…",
            mcp: "MCP sur cet ordinateur (commande + arguments)",
            add: "Ajouter un MCP",
            save: "Enregistrer",
            forget: "Oublier cet appareil",
            open: "Réglages",
            quit: "Quitter",
            connected: "Relié à l'instance",
            disconnected: "Hors ligne",
            kicker: "AUTONOMOUS",
            url_lead: "Indique l'adresse que ce PC peut joindre.",
            name_required: "Donne un nom à cet ordinateur.",
            mcp_name: "Nom",
            mcp_cmd: "Commande",
            mcp_args: "Arguments",
            remove: "Retirer",
            mcp_empty: "Aucun serveur MCP.",
            steps: ["Lien", "Code", "Actif"],
            notify_title: "Notifications",
            notify_badge: "Pastille sur l'icône près de l'horloge",
            notify_toast: "Message à l'écran",
            notify_sound: "Son",
            notify_test: "Tester la notification",
            notify_test_title: "Compagnon Autonomous",
            notify_test_body: "Ceci est une notification de test.",
            notify_off: "Coche au moins une option de notification.",
            notify_persist: "Garder les notifications à l'écran",
            notify_persist_help: "Elles restent jusqu'à un clic : sur la notification pour l'ouvrir, ou sur X pour la fermer.",
            launch_at_login: "Lancer à l'ouverture de session",
            launch_at_login_help: "Démarre avec ta session Windows, Linux ou macOS, seulement dans la zone de notification (pas de fenêtre). Le compagnon a besoin du bureau, donc pas avant la connexion.",
            update_title: "Mise à jour",
            update_checking: "Vérification…",
            update_current: "Version installée",
            update_ready: "Une mise à jour est disponible",
            update_latest: "À jour",
            update_building: "L'instance compile encore le compagnon…",
            update_installing: "Téléchargement et installation…",
            update_btn_check: "Vérifier",
            update_btn_install: "Mettre à jour",
            update_dev: "Build de développement — pas de mise à jour automatique.",
            update_offline: "Relie le compagnon pour vérifier les mises à jour.",
            update_server_older: "L'instance sert un binaire plus ancien",
            toast_open: "Ouvrir",
            toast_dismiss: "Fermer",
            pending_title: "Notifications",
            pending_empty: "Aucune notification.",
            pending_open: "Ouvrir la conversation",
            kind_approval: "Confirmation",
            kind_clarify: "Question",
            kind_vault: "Mot de passe / secret",
            kind_desk: "Bureau",
            kind_delete: "Suppression",
            kind_notify: "Notification",
        }
    } else {
        Texts {
            title: "Autonomous companion",
            url: "Instance URL",
            name: "Name of this computer",
            next: "Next",
            code_hint: "In Autonomous: Settings → Companions → Approve this code.",
            waiting: "Waiting for approval…",
            mcp: "MCP on this computer (command + arguments)",
            add: "Add an MCP",
            save: "Save",
            forget: "Forget this device",
            open: "Settings",
            quit: "Quit",
            connected: "Connected to the instance",
            disconnected: "Offline",
            kicker: "AUTONOMOUS",
            url_lead: "Use the address this PC can reach.",
            name_required: "Give this computer a name.",
            mcp_name: "Name",
            mcp_cmd: "Command",
            mcp_args: "Arguments",
            remove: "Remove",
            mcp_empty: "No MCP server.",
            steps: ["Link", "Code", "Live"],
            notify_title: "Notifications",
            notify_badge: "Badge on the icon by the clock",
            notify_toast: "Message on screen",
            notify_sound: "Sound",
            notify_test: "Test notification",
            notify_test_title: "Autonomous companion",
            notify_test_body: "This is a test notification.",
            notify_off: "Turn on at least one notification option.",
            notify_persist: "Keep notifications on screen",
            notify_persist_help: "They stay until you click them to open, or click X to dismiss.",
            launch_at_login: "Start when you sign in",
            launch_at_login_help: "Starts with your Windows, Linux, or macOS session in the notification area only (no window). The companion needs the desktop, so it does not run before you sign in.",
            update_title: "Update",
            update_checking: "Checking…",
            update_current: "Installed version",
            update_ready: "An update is available",
            update_latest: "Up to date",
            update_building: "The instance is still compiling the companion…",
            update_installing: "Downloading and installing…",
            update_btn_check: "Check",
            update_btn_install: "Update now",
            update_dev: "Development build — automatic updates are skipped.",
            update_offline: "Connect the companion to check for updates.",
            update_server_older: "The instance is serving an older binary",
            toast_open: "Open",
            toast_dismiss: "Dismiss",
            pending_title: "Notifications",
            pending_empty: "No notifications.",
            pending_open: "Open conversation",
            kind_approval: "Approval",
            kind_clarify: "Question",
            kind_vault: "Password / secret",
            kind_desk: "Desktop",
            kind_delete: "Delete bots",
            kind_notify: "Notification",
        }
    }
}

#[derive(Clone)]
struct InboxItem {
    id: String,
    bot: String,
    label: String,
    kind: String,
    title: String,
    body: String,
    url: String,
    /// ISO timestamp from the server (or local clock) — newest first in the inbox.
    created_at: String,
    /// Local toast/notify (not a server wait card) — removed when opened.
    local: bool,
}

fn inbox_card_body(item: &InboxItem) -> String {
    crate::inbox_display::card_body(
        &item.kind,
        item.local,
        &item.title,
        &item.body,
        &item.label,
        &item.bot,
    )
}

fn sys_locale() -> String {
    std::env::var("LANG")
        .or_else(|_| std::env::var("LC_ALL"))
        .unwrap_or_else(|_| {
            if cfg!(windows) {
                "fr".into()
            } else {
                "en".into()
            }
        })
        .to_lowercase()
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Step {
    Url,
    Code,
    Run,
}

enum PairEvent {
    Started(PairStart),
    Approved { device_id: String, device_token: String },
    Failed(String),
    Status(String),
}

enum TrayCmd {
    /// Left-click tray: compact pending list above the clock.
    Flyout,
    /// Context menu: full companion settings window.
    Settings,
    Quit,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum WindowMode {
    /// Full settings UI (pairing, MCP, prefs).
    Settings,
    /// Compact notification inbox near the system tray.
    Flyout,
}

const FLYOUT_W: f32 = 360.0;
const FLYOUT_H: f32 = 480.0;
const SETTINGS_W: f32 = 480.0;
const SETTINGS_H: f32 = 680.0;

pub struct CompanionApp {
    texts: Texts,
    config: Config,
    step: Step,
    name: String,
    error: String,
    note: String,
    online: bool,
    pair_rx: Option<Receiver<PairEvent>>,
    cmd_tx: Option<Sender<Command>>,
    status_rx: Option<Receiver<Status>>,
    /// Must stay alive — dropping muda items disables the tray menu on Windows.
    _tray_open_item: Option<tray_icon::menu::MenuItem>,
    _tray_quit_item: Option<tray_icon::menu::MenuItem>,
    tray_rx: Option<Receiver<TrayCmd>>,
    quit: bool,
    update_started: bool,
    /// When true (sign-in `--tray`), install on tunnel connect without asking.
    update_auto_install: bool,
    update_tx: Option<Sender<()>>,
    alert: bool,
    alert_url: String,
    click_tx: Sender<String>,
    click_rx: Receiver<String>,
    /// Server-side human waits (vault / approval / …).
    pending_waits: Vec<PendingItem>,
    pending_rx: Option<Receiver<Vec<PendingItem>>>,
    /// Local notify_user / test alerts until the user opens them.
    local_inbox: Vec<InboxItem>,
    /// Shared with the tunnel bridge + tray pump (works while the window is SW_HIDE).
    live: Arc<LiveNotify>,
    /// Cloned into the tunnel bridge to wake egui after an alert (may still be frozen under SW_HIDE).
    egui_ctx: egui::Context,
    tray: Option<tray_icon::TrayIcon>,
    blink_on: bool,
    last_blink: Instant,
    window_mode: WindowMode,
    /// Set when a flyout inbox click should tuck the window away after open_url.
    hide_to_tray: bool,
    /// Sign-in `--tray`: keep calling SW_HIDE until HWND exists (or user opens UI).
    tray_hide_left: u8,
    /// Manual / Settings update card (auto-update on tunnel connect still runs).
    update_ui: UpdateUi,
    update_ui_rx: Option<Receiver<UpdateUiEvent>>,
    update_busy: bool,
    last_update_check: Instant,
}

#[derive(Clone)]
enum UpdateUi {
    Idle,
    Checking,
    UpToDate { remote: String },
    Available { remote: String },
    ServerOlder { remote: String },
    Building { remote: String },
    Installing,
    Error(String),
    DevSkipped,
}

enum UpdateUiEvent {
    Checked(Result<CheckResult, String>),
    Installed(Result<bool, String>),
}

impl CompanionApp {
    fn new(ctx: egui::Context, start_hidden: bool) -> Self {
        let config = config::load();
        let paired = !config.device_token.is_empty();
        let (click_tx, click_rx) = mpsc::channel();
        let live = LiveNotify::new(&config);
        let mut app = Self {
            texts: texts(),
            name: config::default_device_name(),
            step: if paired { Step::Run } else { Step::Url },
            config,
            error: String::new(),
            note: String::new(),
            online: false,
            pair_rx: None,
            cmd_tx: None,
            status_rx: None,
            _tray_open_item: None,
            _tray_quit_item: None,
            tray_rx: None,
            quit: false,
            update_started: false,
            // Only silent-install when started for the tray — not when the user
            // opened the window (that was killing the UI right after launch).
            update_auto_install: start_hidden,
            update_tx: None,
            alert: false,
            alert_url: String::new(),
            click_tx,
            click_rx,
            pending_waits: Vec::new(),
            pending_rx: None,
            local_inbox: Vec::new(),
            live,
            egui_ctx: ctx.clone(),
            tray: None,
            blink_on: false,
            last_blink: Instant::now(),
            window_mode: WindowMode::Settings,
            // Autostart (--tray): tuck away as soon as the HWND exists.
            hide_to_tray: start_hidden,
            // ~30 × 200 ms — HWND is often missing on the very first frame.
            tray_hide_left: if start_hidden { 30 } else { 0 },
            update_ui: UpdateUi::Idle,
            update_ui_rx: None,
            update_busy: false,
            // Force a check soon after pairing / open.
            last_update_check: Instant::now()
                .checked_sub(Duration::from_secs(10_000))
                .unwrap_or_else(Instant::now),
        };
        app.install_tray(ctx);
        if app.config.launch_at_login {
            // Rewrite Startup entry so upgrades pick up --tray.
            app.apply_launch(true);
        }
        if paired {
            app.start_tunnel();
            app.request_update_check();
        }
        app
    }

    fn apply_launch(&mut self, on: bool) {
        self.config.launch_at_login = on;
        match autostart::apply(on) {
            Ok(()) => self.error.clear(),
            Err(err) => {
                self.error = err;
                self.config.launch_at_login = false;
            }
        }
        let _ = config::save(&self.config);
    }

    fn launch_row(&mut self, ui: &mut egui::Ui) {
        ui.add_space(12.0);
        let mut on = self.config.launch_at_login;
        if ui.checkbox(&mut on, self.texts.launch_at_login).changed() {
            self.apply_launch(on);
        }
        ui.label(
            egui::RichText::new(self.texts.launch_at_login_help)
                .color(MUTED)
                .size(13.0),
        );
    }

    fn install_tray(&mut self, ctx: egui::Context) {
        use tray_icon::menu::{Menu, MenuItem};
        use tray_icon::TrayIconBuilder;
        let open = MenuItem::new(self.texts.open, true, None);
        let quit = MenuItem::new(self.texts.quit, true, None);
        let open_id = open.id().clone();
        let quit_id = quit.id().clone();
        let menu = Menu::new();
        let _ = menu.append(&open);
        let _ = menu.append(&quit);
        // Keep items alive for the whole process — muda disables them on drop.
        self._tray_open_item = Some(open);
        self._tray_quit_item = Some(quit);
        let rgba = mark_pixels(TRAY_ICON, false);
        let Ok(icon) = tray_icon::Icon::from_rgba(rgba, TRAY_ICON, TRAY_ICON) else {
            return;
        };
        self.tray = TrayIconBuilder::new()
            .with_menu(Box::new(menu))
            .with_menu_on_left_click(false)
            .with_tooltip(self.texts.title)
            .with_icon(icon)
            .build()
            .ok();

        let (tray_tx, tray_rx) = mpsc::channel();
        self.tray_rx = Some(tray_rx);
        // While the window is hidden, eframe may stop calling update() — pump tray
        // events on a side thread and wake egui so Open/Quit still work.
        // (TrayIcon is !Send — icon blink stays on the egui thread via tick_blink.)
        thread::spawn(move || {
            use tray_icon::menu::MenuEvent;
            use tray_icon::{MouseButton, MouseButtonState, TrayIconEvent};
            let mut last_wake = Instant::now();
            loop {
                while let Ok(event) = MenuEvent::receiver().try_recv() {
                    if event.id == quit_id {
                        // Don't wait for a hidden egui frame — exit immediately.
                        let _ = tray_tx.send(TrayCmd::Quit);
                        std::process::exit(0);
                    }
                    if event.id == open_id {
                        #[cfg(windows)]
                        win_show_main_window();
                        let _ = tray_tx.send(TrayCmd::Settings);
                        ctx.request_repaint();
                    }
                }
                while let Ok(event) = TrayIconEvent::receiver().try_recv() {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        #[cfg(windows)]
                        win_show_main_window();
                        let _ = tray_tx.send(TrayCmd::Flyout);
                        ctx.request_repaint();
                    }
                }
                if last_wake.elapsed() >= Duration::from_millis(250) {
                    last_wake = Instant::now();
                    ctx.request_repaint();
                }
                thread::sleep(Duration::from_millis(50));
            }
        });
    }

    fn open_browser(&self) {
        let url = self.config.instance_url.trim();
        if url.is_empty() {
            return;
        }
        open_url(&self.config, url);
    }

    fn test_notification(&mut self) {
        if !self.config.notify_badge && !self.config.notify_toast && !self.config.notify_sound {
            self.note = self.texts.notify_off.into();
            return;
        }
        self.fire_alert(
            self.texts.notify_test_title,
            self.texts.notify_test_body,
            "",
            true,
        );
    }

    fn fire_alert(&mut self, title: &str, body: &str, bot: &str, report: bool) {
        // Settings → Test notification (window is open). Tunnel alerts use deliver_alert_now.
        self.live.sync_from(&self.config);
        let open = config::discussion_url(&self.config.instance_url, bot);
        if !open.is_empty() {
            self.alert_url = open.clone();
        }
        let now_ms = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0);
        self.local_inbox.push(InboxItem {
            id: format!("notify:{bot}:{now_ms}"),
            bot: bot.to_string(),
            label: bot.to_string(),
            kind: "notify".into(),
            title: title.to_string(),
            body: body.to_string(),
            url: if open.is_empty() {
                self.config.instance_url.trim().trim_end_matches('/').to_string()
            } else {
                open.clone()
            },
            created_at: format!("{now_ms:020}"),
            local: true,
        });
        self.note = if body.is_empty() {
            title.to_string()
        } else {
            format!("{title} — {body}")
        };
        if self.config.notify_badge {
            self.alert = true;
            self.refresh_tray_attention();
        }
        if self.config.notify_toast {
            let title = title.to_string();
            let body = body.to_string();
            let sound = self.config.notify_sound;
            let clicks = self.click_tx.clone();
            let persist = self.config.persistent_notifications;
            let labels = (self.texts.toast_open, self.texts.toast_dismiss);
            if report {
                if let Err(err) = show_toast(&title, &body, sound, persist, labels, open, clicks) {
                    self.error = err;
                }
            } else {
                thread::spawn(move || {
                    let _ = show_toast(&title, &body, sound, persist, labels, open, clicks);
                });
            }
        } else if self.config.notify_sound {
            ding();
        }
    }

    fn clear_alert(&mut self) {
        if !self.alert && self.local_inbox.is_empty() {
            return;
        }
        self.alert = false;
        self.alert_url.clear();
        self.refresh_tray_attention();
    }

    fn has_attention(&self) -> bool {
        self.config.notify_badge
            && (!self.pending_waits.is_empty() || !self.local_inbox.is_empty() || self.alert)
    }

    fn inbox_items(&self) -> Vec<InboxItem> {
        let mut items: Vec<InboxItem> = self
            .pending_waits
            .iter()
            .map(|p| {
                let base = self.config.instance_url.trim().trim_end_matches('/');
                let url = if p.path.starts_with('/') && !base.is_empty() {
                    format!("{base}{}", p.path)
                } else if !p.bot.is_empty() {
                    config::discussion_url(&self.config.instance_url, &p.bot)
                } else {
                    base.to_string()
                };
                InboxItem {
                    id: p.id.clone(),
                    bot: p.bot.clone(),
                    label: if p.label.is_empty() {
                        p.bot.clone()
                    } else {
                        p.label.clone()
                    },
                    kind: p.kind.clone(),
                    title: p.title.clone(),
                    body: p.body.clone(),
                    url,
                    created_at: p.created_at.clone(),
                    local: false,
                }
            })
            .collect();
        for local in &self.local_inbox {
            if items.iter().any(|i| i.bot == local.bot && !i.local) {
                // Prefer the concrete wait card over a generic notify for the same bot.
                continue;
            }
            items.push(local.clone());
        }
        items.sort_by(|a, b| b.created_at.cmp(&a.created_at));
        items
    }

    fn kind_label(&self, kind: &str) -> &str {
        match kind {
            "approval_request" => self.texts.kind_approval,
            "clarify_request" => self.texts.kind_clarify,
            "vault_request" => self.texts.kind_vault,
            "desk_request" => self.texts.kind_desk,
            "bot_delete" => self.texts.kind_delete,
            _ => self.texts.kind_notify,
        }
    }

    fn refresh_tray_attention(&mut self) {
        let attention = self.has_attention();
        self.live.attention.store(attention, Ordering::Relaxed);
        if !attention {
            self.blink_on = false;
            self.alert = false;
        }
        self.apply_tray_icon();
        if let Some(tray) = &self.tray {
            if attention {
                let n = self.inbox_items().len().max(1);
                let tip = format!("{} ({n})", self.texts.pending_title);
                let _ = tray.set_tooltip(Some(tip));
            } else {
                let _ = tray.set_tooltip(Some(self.texts.title));
            }
        }
    }

    fn tick_blink(&mut self) {
        if !self.has_attention() {
            if self.blink_on {
                self.blink_on = false;
                self.apply_tray_icon();
            }
            return;
        }
        if self.last_blink.elapsed() < Duration::from_millis(500) {
            return;
        }
        self.last_blink = Instant::now();
        self.blink_on = !self.blink_on;
        self.apply_tray_icon();
    }

    fn apply_tray_icon(&self) {
        let Some(tray) = &self.tray else { return };
        let lit = self.has_attention() && self.blink_on;
        let Ok(icon) = tray_icon::Icon::from_rgba(mark_pixels(TRAY_ICON, lit), TRAY_ICON, TRAY_ICON)
        else {
            return;
        };
        let _ = tray.set_icon(Some(icon));
    }

    fn spawn_pending_poll(&mut self) {
        // Drop the previous receiver so the old poller exits on send failure.
        self.pending_rx = None;
        if self.config.device_token.is_empty() {
            return;
        }
        let (tx, rx) = mpsc::channel();
        self.pending_rx = Some(rx);
        let config = self.config.clone();
        let live = Arc::clone(&self.live);
        thread::spawn(move || loop {
            let items = api::pending(&config).unwrap_or_default();
            // Blink even while egui is frozen (SW_HIDE) — drain_pending may lag.
            if live.badge.load(Ordering::Relaxed) && !items.is_empty() {
                live.attention.store(true, Ordering::Relaxed);
            }
            if tx.send(items).is_err() {
                break;
            }
            thread::sleep(Duration::from_secs(4));
        });
    }

    fn drain_pending(&mut self) {
        let Some(rx) = self.pending_rx.as_ref() else {
            return;
        };
        let mut latest = None;
        while let Ok(items) = rx.try_recv() {
            latest = Some(items);
        }
        let Some(items) = latest else {
            return;
        };
        let changed = items.len() != self.pending_waits.len()
            || items.iter().map(|i| i.id.as_str()).ne(self.pending_waits.iter().map(|i| i.id.as_str()));
        self.pending_waits = items;
        if changed {
            if !self.pending_waits.is_empty() {
                self.alert = true;
            }
            self.refresh_tray_attention();
        }
    }

    fn open_inbox_item(&mut self, item: &InboxItem) {
        if !item.url.is_empty() {
            open_url(&self.config, &item.url);
        } else {
            self.open_browser();
        }
        if item.local {
            self.local_inbox.retain(|i| i.id != item.id);
        }
        if self.alert_url == item.url {
            self.alert_url.clear();
        }
        if self.local_inbox.is_empty() && self.pending_waits.is_empty() {
            self.alert = false;
        }
        self.refresh_tray_attention();
        // Flyout would sit above the browser — tuck it away after the click.
        if self.window_mode == WindowMode::Flyout {
            self.hide_to_tray = true;
        }
    }

    fn place_flyout(&self, ctx: &egui::Context) {
        // Title bar + close (X), but not resizable / maximizable / movable.
        ctx.send_viewport_cmd(egui::ViewportCommand::Decorations(true));
        ctx.send_viewport_cmd(egui::ViewportCommand::Resizable(false));
        ctx.send_viewport_cmd(egui::ViewportCommand::MinInnerSize(egui::vec2(
            FLYOUT_W, FLYOUT_H,
        )));
        ctx.send_viewport_cmd(egui::ViewportCommand::InnerSize(egui::vec2(
            FLYOUT_W, FLYOUT_H,
        )));
        ctx.send_viewport_cmd(egui::ViewportCommand::WindowLevel(
            egui::WindowLevel::Normal,
        ));

        #[cfg(windows)]
        if win_pin_flyout_bottom_right(FLYOUT_W, FLYOUT_H, 12) {
            return;
        }

        let margin = 12.0_f32;
        let ppp = ctx.pixels_per_point().max(0.5);
        let (left, top, right, bottom) = if let Some([l, t, r, b]) = win_work_area() {
            (l as f32 / ppp, t as f32 / ppp, r as f32 / ppp, b as f32 / ppp)
        } else {
            let screen = ctx
                .input(|i| i.viewport().monitor_size)
                .unwrap_or(egui::vec2(1920.0, 1080.0));
            (0.0, 0.0, screen.x, screen.y)
        };
        // Approximate title-bar height so the outer frame stays in the work area.
        let chrome = 32.0;
        let x = (right - FLYOUT_W - margin).max(left + margin);
        let y = (bottom - FLYOUT_H - chrome - margin).max(top + margin);
        ctx.send_viewport_cmd(egui::ViewportCommand::OuterPosition(egui::pos2(x, y)));
    }

    fn place_settings(&self, ctx: &egui::Context) {
        ctx.send_viewport_cmd(egui::ViewportCommand::Decorations(true));
        ctx.send_viewport_cmd(egui::ViewportCommand::Resizable(true));
        ctx.send_viewport_cmd(egui::ViewportCommand::MinInnerSize(egui::vec2(
            420.0, 560.0,
        )));
        ctx.send_viewport_cmd(egui::ViewportCommand::InnerSize(egui::vec2(
            SETTINGS_W,
            SETTINGS_H,
        )));
        ctx.send_viewport_cmd(egui::ViewportCommand::WindowLevel(
            egui::WindowLevel::Normal,
        ));
        #[cfg(windows)]
        {
            let hwnd = win_find_main_hwnd();
            if !hwnd.is_null() {
                win_apply_settings_chrome(hwnd);
            }
        }
        let ppp = ctx.pixels_per_point().max(0.5);
        if let Some([left, top, right, bottom]) = win_work_area() {
            let left = left as f32 / ppp;
            let top = top as f32 / ppp;
            let right = right as f32 / ppp;
            let bottom = bottom as f32 / ppp;
            let x = left + ((right - left) - SETTINGS_W) * 0.5;
            let y = top + ((bottom - top) - SETTINGS_H) * 0.5;
            ctx.send_viewport_cmd(egui::ViewportCommand::OuterPosition(egui::pos2(
                x.max(left),
                y.max(top),
            )));
        }
    }

    fn show_flyout(&mut self, ctx: &egui::Context) {
        if !self.config.device_token.is_empty() {
            self.step = Step::Run;
        }
        self.window_mode = WindowMode::Flyout;
        self.tray_hide_left = 0;
        // Show first — SW_RESTORE can stomp size/pos — then measure & pin.
        #[cfg(windows)]
        win_show_main_window();
        ctx.send_viewport_cmd(egui::ViewportCommand::Visible(true));
        ctx.send_viewport_cmd(egui::ViewportCommand::Minimized(false));
        self.place_flyout(ctx);
        ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
        ctx.request_repaint();
    }

    fn show_settings_window(&mut self, ctx: &egui::Context) {
        if !self.config.device_token.is_empty() && matches!(self.step, Step::Url | Step::Code) {
            self.step = Step::Run;
        }
        self.window_mode = WindowMode::Settings;
        self.tray_hide_left = 0;
        #[cfg(windows)]
        win_show_main_window();
        ctx.send_viewport_cmd(egui::ViewportCommand::Visible(true));
        ctx.send_viewport_cmd(egui::ViewportCommand::Minimized(false));
        self.place_settings(ctx);
        ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
        ctx.request_repaint();
    }

    fn drain_tray(&mut self, ctx: &egui::Context) {
        let Some(rx) = self.tray_rx.as_ref() else {
            return;
        };
        let mut flyout = false;
        let mut settings = false;
        let mut quit = false;
        while let Ok(cmd) = rx.try_recv() {
            match cmd {
                TrayCmd::Flyout => flyout = true,
                TrayCmd::Settings => settings = true,
                TrayCmd::Quit => quit = true,
            }
        }
        if quit {
            self.request_quit();
        } else if settings {
            self.show_settings_window(ctx);
        } else if flyout {
            self.show_flyout(ctx);
        }
    }

    fn start_tunnel(&mut self) {
        if self.cmd_tx.is_some() {
            return;
        }
        let (cmd_tx, cmd_rx) = mpsc::channel();
        let (raw_tx, raw_rx) = mpsc::channel();
        let (status_tx, status_rx) = mpsc::channel();
        let config = self.config.clone();
        thread::spawn(move || tunnel::serve(config, cmd_rx, raw_tx));
        // Bridge: toast / sound / inbox queue immediately — egui `update()` may not
        // run while the window is SW_HIDE, so drain_status alone is not enough.
        let live = Arc::clone(&self.live);
        let click_tx = self.click_tx.clone();
        let toast_open = self.texts.toast_open;
        let toast_dismiss = self.texts.toast_dismiss;
        let egui_ctx = self.egui_ctx.clone();
        thread::spawn(move || {
            while let Ok(event) = raw_rx.recv() {
                if let Status::Alert {
                    ref title,
                    ref body,
                    ref bot,
                } = event
                {
                    deliver_alert_now(
                        &live,
                        title,
                        body,
                        bot,
                        click_tx.clone(),
                        (toast_open, toast_dismiss),
                    );
                    #[cfg(windows)]
                    win_wake_hidden_window();
                    egui_ctx.request_repaint();
                }
                if status_tx.send(event).is_err() {
                    break;
                }
            }
        });
        self.cmd_tx = Some(cmd_tx);
        self.status_rx = Some(status_rx);
        self.spawn_update();
    }

    fn spawn_update(&mut self) {
        if self.update_started || self.config.device_token.is_empty() {
            return;
        }
        self.update_started = true;
        let (tx, rx) = mpsc::channel();
        self.update_tx = Some(tx);
        let config = self.config.clone();
        let auto_install = self.update_auto_install;
        thread::spawn(move || update::watch(config, rx, auto_install));
    }

    fn request_update_check(&mut self) {
        if self.update_busy || self.config.device_token.is_empty() {
            return;
        }
        self.update_busy = true;
        self.update_ui = UpdateUi::Checking;
        self.last_update_check = Instant::now();
        let (tx, rx) = mpsc::channel();
        self.update_ui_rx = Some(rx);
        let config = self.config.clone();
        thread::spawn(move || {
            let _ = tx.send(UpdateUiEvent::Checked(update::check(&config)));
        });
    }

    fn request_update_install(&mut self) {
        if self.update_busy || self.config.device_token.is_empty() {
            return;
        }
        self.update_busy = true;
        self.update_ui = UpdateUi::Installing;
        let (tx, rx) = mpsc::channel();
        self.update_ui_rx = Some(rx);
        let config = self.config.clone();
        thread::spawn(move || {
            let _ = tx.send(UpdateUiEvent::Installed(update::install(&config)));
        });
    }

    fn drain_update_ui(&mut self) {
        let Some(rx) = self.update_ui_rx.as_ref() else {
            return;
        };
        let mut last = None;
        while let Ok(ev) = rx.try_recv() {
            last = Some(ev);
        }
        let Some(ev) = last else {
            return;
        };
        self.update_busy = false;
        self.update_ui_rx = None;
        match ev {
            UpdateUiEvent::Checked(Ok(result)) => {
                self.update_ui = match result {
                    CheckResult::UpToDate { version } => UpdateUi::UpToDate { remote: version },
                    CheckResult::Available { version } => UpdateUi::Available { remote: version },
                    CheckResult::ServerOlder { version } => {
                        UpdateUi::ServerOlder { remote: version }
                    }
                    CheckResult::Building { version } => UpdateUi::Building { remote: version },
                    CheckResult::NotInstallable => UpdateUi::DevSkipped,
                    CheckResult::Unavailable { detail } => UpdateUi::Error(detail),
                };
            }
            UpdateUiEvent::Checked(Err(err)) => {
                self.update_ui = UpdateUi::Error(err);
            }
            UpdateUiEvent::Installed(Ok(true)) => {
                // New process already spawned by update::install — leave this one.
                std::process::exit(0);
            }
            UpdateUiEvent::Installed(Ok(false)) => {
                self.update_ui = UpdateUi::UpToDate {
                    remote: crate::version::autonomous_version().into(),
                };
            }
            UpdateUiEvent::Installed(Err(err)) => {
                self.update_ui = UpdateUi::Error(err);
            }
        }
    }

    fn maybe_auto_check_update(&mut self) {
        if self.config.device_token.is_empty() || self.update_busy {
            return;
        }
        if !matches!(self.window_mode, WindowMode::Settings) || self.step != Step::Run {
            return;
        }
        if self.last_update_check.elapsed() < Duration::from_secs(120) {
            return;
        }
        self.request_update_check();
    }

    fn ui_update_card(&mut self, ui: &mut egui::Ui) {
        show_card(ui, |ui| {
            ui.label(egui::RichText::new(self.texts.update_title).strong().color(INK));
            ui.add_space(4.0);
            ui.label(
                egui::RichText::new(format!(
                    "{} v{}",
                    self.texts.update_current,
                    crate::version::autonomous_version()
                ))
                .color(MUTED)
                .size(13.0),
            );
            ui.add_space(6.0);
            if self.config.device_token.is_empty() {
                ui.label(
                    egui::RichText::new(self.texts.update_offline)
                        .color(MUTED)
                        .size(13.0),
                );
                return;
            }
            let status_line = match &self.update_ui {
                UpdateUi::Idle => None,
                UpdateUi::Checking => Some((self.texts.update_checking.to_string(), MUTED)),
                UpdateUi::UpToDate { remote } => {
                    let msg = if remote.is_empty() {
                        self.texts.update_latest.to_string()
                    } else {
                        format!("{} (v{remote})", self.texts.update_latest)
                    };
                    Some((msg, OK))
                }
                UpdateUi::Available { remote } => {
                    let msg = if remote.is_empty() {
                        self.texts.update_ready.to_string()
                    } else {
                        format!("{} : v{remote}", self.texts.update_ready)
                    };
                    Some((msg, ACCENT))
                }
                UpdateUi::ServerOlder { remote } => {
                    let msg = if remote.is_empty() {
                        self.texts.update_server_older.to_string()
                    } else {
                        format!("{} (v{remote}).", self.texts.update_server_older)
                    };
                    Some((msg, MUTED))
                }
                UpdateUi::Building { remote } => {
                    let msg = if remote.is_empty() {
                        self.texts.update_building.to_string()
                    } else {
                        format!("{} (v{remote})", self.texts.update_building)
                    };
                    Some((msg, MUTED))
                }
                UpdateUi::Installing => Some((self.texts.update_installing.to_string(), ACCENT)),
                UpdateUi::DevSkipped => Some((self.texts.update_dev.to_string(), MUTED)),
                UpdateUi::Error(err) => Some((err.clone(), DANGER)),
            };
            if let Some((text, color)) = status_line {
                ui.label(egui::RichText::new(text).color(color).size(13.0));
                ui.add_space(8.0);
            }
            let can_install = matches!(self.update_ui, UpdateUi::Available { .. })
                && !self.update_busy;
            let can_check = !self.update_busy
                && !matches!(
                    self.update_ui,
                    UpdateUi::DevSkipped | UpdateUi::Installing
                );
            if can_install {
                if self
                    .primary(ui, self.texts.update_btn_install)
                    .clicked()
                {
                    self.request_update_install();
                }
                ui.add_space(6.0);
            }
            if can_check {
                let label = if matches!(self.update_ui, UpdateUi::Available { .. }) {
                    self.texts.update_btn_check
                } else if matches!(self.update_ui, UpdateUi::Checking) {
                    self.texts.update_checking
                } else {
                    self.texts.update_btn_check
                };
                let enabled = !matches!(self.update_ui, UpdateUi::Checking);
                ui.add_enabled_ui(enabled, |ui| {
                    if web_button(ui, label, Btn::Normal, Some(ui.available_width())).clicked()
                    {
                        self.request_update_check();
                    }
                });
            }
        });
    }

    fn begin_pair(&mut self) {
        self.error.clear();
        let instance = match config::normalize_url(&self.config.instance_url) {
            Ok(url) => url,
            Err(err) => {
                self.error = err;
                return;
            }
        };
        self.config.instance_url = instance.clone();
        let name = self.name.trim().to_string();
        if name.is_empty() {
            self.error = self.texts.name_required.into();
            return;
        }
        let (tx, rx) = mpsc::channel();
        self.pair_rx = Some(rx);
        self.step = Step::Code;
        thread::spawn(move || {
            let started = match api::pair(&instance, &name) {
                Ok(started) => started,
                Err(err) => {
                    let _ = tx.send(PairEvent::Failed(err));
                    return;
                }
            };
            let pair_id = started.pair_id.clone();
            let secret = started.poll_secret.clone();
            let _ = tx.send(PairEvent::Started(started));
            for _ in 0..450 {
                thread::sleep(Duration::from_secs(2));
                match api::poll(&instance, &pair_id, &secret) {
                    Ok(polled) if polled.status == "approved" => {
                        if let Some(token) = polled.device_token {
                            let _ = tx.send(PairEvent::Approved {
                                device_id: polled.device_id.unwrap_or_default(),
                                device_token: token,
                            });
                            return;
                        }
                        let _ = tx.send(PairEvent::Status(polled.status));
                    }
                    Ok(polled) if polled.status == "denied" || polled.status == "expired" => {
                        let _ = tx.send(PairEvent::Failed(polled.status));
                        return;
                    }
                    Ok(polled) => {
                        let _ = tx.send(PairEvent::Status(polled.status));
                    }
                    Err(err) => {
                        let _ = tx.send(PairEvent::Failed(err));
                        return;
                    }
                }
            }
            let _ = tx.send(PairEvent::Failed("expired".into()));
        });
    }

    fn drain_pair(&mut self) {
        let events = {
            let Some(rx) = self.pair_rx.as_ref() else {
                return;
            };
            let mut events = Vec::new();
            while let Ok(event) = rx.try_recv() {
                events.push(event);
            }
            events
        };
        for event in events {
            match event {
                PairEvent::Started(started) => {
                    self.note = started.user_code;
                }
                PairEvent::Approved { device_id, device_token } => {
                    self.config.device_id = device_id;
                    self.config.device_token = device_token;
                    self.error.clear();
                    // Connect immediately — don't park on Options waiting for Save.
                    self.save_options();
                }
                PairEvent::Failed(err) => {
                    self.error = err;
                    self.step = Step::Url;
                }
                PairEvent::Status(status) => {
                    if self.note.is_empty() {
                        self.note = status;
                    }
                }
            }
        }
    }

    fn drain_clicks(&mut self) {
        while let Ok(url) = self.click_rx.try_recv() {
            // Toast handler already shell_open'd (egui may be frozen); just clear the card.
            self.local_inbox.retain(|i| i.url != url);
            if self.alert_url == url {
                self.alert_url.clear();
            }
            if self.local_inbox.is_empty() && self.pending_waits.is_empty() {
                self.alert = false;
            }
            self.refresh_tray_attention();
        }
    }

    fn drain_status(&mut self) {
        let events = {
            let Some(rx) = self.status_rx.as_ref() else {
                return;
            };
            let mut events = Vec::new();
            while let Ok(event) = rx.try_recv() {
                events.push(event);
            }
            events
        };
        for event in events {
            match event {
                Status::Connected => {
                    self.online = true;
                    self.note = self.texts.connected.into();
                    if let Some(tx) = &self.update_tx {
                        let _ = tx.send(());
                    }
                    // Refresh the Update card (interactive launches no longer
                    // auto-install here — that was closing the window instantly).
                    self.request_update_check();
                    self.spawn_pending_poll();
                }
                Status::Disconnected(message) => {
                    self.online = false;
                    self.note = format!("{} — {message}", self.texts.disconnected);
                    self.pending_rx = None;
                }
                Status::Note(message) => self.error = message,
                // Toast already fired by the tunnel bridge; only sync the inbox.
                Status::Alert { .. } => {}
            }
        }
        self.merge_bridged_alerts();
    }

    fn merge_bridged_alerts(&mut self) {
        let queued = self.live.take_queued();
        if queued.is_empty() {
            return;
        }
        for item in queued {
            if !item.url.is_empty() {
                self.alert_url = item.url.clone();
            }
            self.note = if item.body.is_empty() {
                item.title.clone()
            } else if item.title.is_empty() {
                item.body.clone()
            } else {
                format!("{} — {}", item.title, item.body)
            };
            self.local_inbox.push(item);
        }
        if self.config.notify_badge {
            self.alert = true;
        }
        self.refresh_tray_attention();
    }

    fn save_options(&mut self) {
        self.error.clear();
        if let Err(err) = config::save(&self.config) {
            self.error = err;
            return;
        }
        self.start_tunnel();
        if let Err(err) = api::set_options(&self.config) {
            self.error = err;
            return;
        }
        if let Some(tx) = &self.cmd_tx {
            let _ = tx.send(Command::Mcp(self.config.mcp.clone()));
        }
        self.step = Step::Run;
    }

    fn forget(&mut self) {
        let _ = api::forget(&self.config);
        if let Some(tx) = self.cmd_tx.take() {
            let _ = tx.send(Command::Shutdown);
        }
        self.status_rx = None;
        self.pending_rx = None;
        self.pending_waits.clear();
        self.local_inbox.clear();
        self.config.device_token.clear();
        self.config.device_id.clear();
        self.config.egress = false;
        self.config.killswitch = false;
        let _ = config::save(&self.config);
        self.online = false;
        self.clear_alert();
        self.step = Step::Url;
    }

    fn request_quit(&mut self) {
        // Tray apps often keep running after ViewportCommand::Close while the
        // window was only hidden — tear down channels/tray then exit for real.
        self.quit = true;
        if let Some(tx) = self.cmd_tx.take() {
            let _ = tx.send(Command::Shutdown);
        }
        self.pending_rx = None;
        self.status_rx = None;
        self.update_tx = None;
        self.tray = None;
        std::process::exit(0);
    }

}

const INK: egui::Color32 = egui::Color32::from_rgb(28, 28, 30);
const MUTED: egui::Color32 = egui::Color32::from_rgb(142, 142, 147);
const ACCENT: egui::Color32 = egui::Color32::from_rgb(240, 140, 18);
const PAPER: egui::Color32 = egui::Color32::from_rgb(255, 255, 255);
const CANVAS: egui::Color32 = egui::Color32::from_rgb(246, 245, 242);
const LINE: egui::Color32 = egui::Color32::from_rgb(231, 231, 235);
const OK: egui::Color32 = egui::Color32::from_rgb(47, 158, 98);
const DANGER: egui::Color32 = egui::Color32::from_rgb(197, 52, 52);

const WINDOW_ICON: u32 = 256;
const TRAY_ICON: u32 = 64;
/// Must match `eframe::run_native` title — used by Win32 FindWindow to restore from tray.
const WINDOW_TITLE: &str = "Autonomous";

#[cfg(windows)]
fn win_find_main_hwnd() -> *mut std::ffi::c_void {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "user32")]
    extern "system" {
        fn FindWindowW(lp_class: *const u16, lp_window: *const u16) -> *mut std::ffi::c_void;
    }
    let title: Vec<u16> = std::ffi::OsStr::new(WINDOW_TITLE)
        .encode_wide()
        .chain(std::iter::once(0))
        .collect();
    unsafe { FindWindowW(std::ptr::null(), title.as_ptr()) }
}

/// Hide without egui `Visible(false)` — that stops the event loop on Windows so tray Open never runs.
#[cfg(windows)]
fn win_hide_main_window() -> bool {
    #[link(name = "user32")]
    extern "system" {
        fn ShowWindow(hwnd: *mut std::ffi::c_void, cmd: i32) -> i32;
    }
    const SW_HIDE: i32 = 0;
    let hwnd = win_find_main_hwnd();
    if hwnd.is_null() {
        return false;
    }
    unsafe {
        ShowWindow(hwnd, SW_HIDE);
    }
    true
}

/// Nudge the hidden main window's message loop without showing it (so egui can drain alerts).
#[cfg(windows)]
fn win_wake_hidden_window() {
    #[link(name = "user32")]
    extern "system" {
        fn PostMessageW(hwnd: *mut std::ffi::c_void, msg: u32, w: usize, l: isize) -> i32;
    }
    const WM_NULL: u32 = 0;
    let hwnd = win_find_main_hwnd();
    if !hwnd.is_null() {
        unsafe {
            PostMessageW(hwnd, WM_NULL, 0, 0);
        }
    }
}

#[cfg(windows)]
fn win_show_main_window() {
    #[link(name = "user32")]
    extern "system" {
        fn ShowWindow(hwnd: *mut std::ffi::c_void, cmd: i32) -> i32;
        fn SetForegroundWindow(hwnd: *mut std::ffi::c_void) -> i32;
    }
    const SW_RESTORE: i32 = 9;
    const SW_SHOW: i32 = 5;
    let hwnd = win_find_main_hwnd();
    if hwnd.is_null() {
        return;
    }
    unsafe {
        ShowWindow(hwnd, SW_RESTORE);
        ShowWindow(hwnd, SW_SHOW);
        SetForegroundWindow(hwnd);
    }
}

/// Desktop work area `[left, top, right, bottom]` in **physical** pixels (excludes the taskbar).
#[cfg(windows)]
fn win_work_area() -> Option<[i32; 4]> {
    #[repr(C)]
    struct Rect {
        left: i32,
        top: i32,
        right: i32,
        bottom: i32,
    }
    #[link(name = "user32")]
    extern "system" {
        fn SystemParametersInfoW(action: u32, ui_param: u32, pv: *mut Rect, win: u32) -> i32;
    }
    const SPI_GETWORKAREA: u32 = 0x0030;
    let mut rect = Rect {
        left: 0,
        top: 0,
        right: 0,
        bottom: 0,
    };
    let ok = unsafe { SystemParametersInfoW(SPI_GETWORKAREA, 0, &mut rect, 0) };
    if ok != 0 {
        Some([rect.left, rect.top, rect.right, rect.bottom])
    } else {
        None
    }
}

#[cfg(windows)]
fn win_apply_flyout_chrome(hwnd: *mut std::ffi::c_void) {
    #[link(name = "user32")]
    extern "system" {
        fn GetWindowLongPtrW(hwnd: *mut std::ffi::c_void, index: i32) -> isize;
        fn SetWindowLongPtrW(hwnd: *mut std::ffi::c_void, index: i32, new: isize) -> isize;
        fn SetWindowPos(
            hwnd: *mut std::ffi::c_void,
            insert_after: *mut std::ffi::c_void,
            x: i32,
            y: i32,
            cx: i32,
            cy: i32,
            flags: u32,
        ) -> i32;
    }
    const GWL_STYLE: i32 = -16;
    const WS_CAPTION: u32 = 0x00C0_0000;
    const WS_SYSMENU: u32 = 0x0008_0000; // close (X)
    const WS_THICKFRAME: u32 = 0x0004_0000; // resizable border
    const WS_MAXIMIZEBOX: u32 = 0x0001_0000;
    const WS_MINIMIZEBOX: u32 = 0x0002_0000;
    const SWP_NOMOVE: u32 = 0x0002;
    const SWP_NOSIZE: u32 = 0x0001;
    const SWP_NOZORDER: u32 = 0x0004;
    const SWP_FRAMECHANGED: u32 = 0x0020;
    unsafe {
        let style = GetWindowLongPtrW(hwnd, GWL_STYLE) as u32;
        let mut next = style | WS_CAPTION | WS_SYSMENU;
        next &= !(WS_THICKFRAME | WS_MAXIMIZEBOX | WS_MINIMIZEBOX);
        if next != style {
            SetWindowLongPtrW(hwnd, GWL_STYLE, next as isize);
            SetWindowPos(
                hwnd,
                std::ptr::null_mut(),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED,
            );
        }
    }
}

#[cfg(windows)]
fn win_apply_settings_chrome(hwnd: *mut std::ffi::c_void) {
    #[link(name = "user32")]
    extern "system" {
        fn GetWindowLongPtrW(hwnd: *mut std::ffi::c_void, index: i32) -> isize;
        fn SetWindowLongPtrW(hwnd: *mut std::ffi::c_void, index: i32, new: isize) -> isize;
        fn SetWindowPos(
            hwnd: *mut std::ffi::c_void,
            insert_after: *mut std::ffi::c_void,
            x: i32,
            y: i32,
            cx: i32,
            cy: i32,
            flags: u32,
        ) -> i32;
    }
    const GWL_STYLE: i32 = -16;
    const WS_CAPTION: u32 = 0x00C0_0000;
    const WS_SYSMENU: u32 = 0x0008_0000;
    const WS_THICKFRAME: u32 = 0x0004_0000;
    const WS_MAXIMIZEBOX: u32 = 0x0001_0000;
    const WS_MINIMIZEBOX: u32 = 0x0002_0000;
    const SWP_NOMOVE: u32 = 0x0002;
    const SWP_NOSIZE: u32 = 0x0001;
    const SWP_NOZORDER: u32 = 0x0004;
    const SWP_FRAMECHANGED: u32 = 0x0020;
    unsafe {
        let style = GetWindowLongPtrW(hwnd, GWL_STYLE) as u32;
        let next = style
            | WS_CAPTION
            | WS_SYSMENU
            | WS_THICKFRAME
            | WS_MAXIMIZEBOX
            | WS_MINIMIZEBOX;
        if next != style {
            SetWindowLongPtrW(hwnd, GWL_STYLE, next as isize);
            SetWindowPos(
                hwnd,
                std::ptr::null_mut(),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED,
            );
        }
    }
}

/// Pin flyout bottom-right of the work area.
///
/// Keeps a normal title bar + close button, but no resize/maximize. Outer size
/// accounts for the non-client frame (``AdjustWindowRectExForDpi``). Re-pinning
/// when already correct is a no-op so we can call this every frame to cancel
/// title-bar drags without flicker.
#[cfg(windows)]
fn win_pin_flyout_bottom_right(logical_w: f32, logical_h: f32, margin_px: i32) -> bool {
    #[repr(C)]
    struct Rect {
        left: i32,
        top: i32,
        right: i32,
        bottom: i32,
    }
    #[link(name = "user32")]
    extern "system" {
        fn GetDpiForWindow(hwnd: *mut std::ffi::c_void) -> u32;
        fn GetWindowLongPtrW(hwnd: *mut std::ffi::c_void, index: i32) -> isize;
        fn GetWindowRect(hwnd: *mut std::ffi::c_void, rect: *mut Rect) -> i32;
        fn AdjustWindowRectExForDpi(
            rect: *mut Rect,
            style: u32,
            menu: i32,
            ex_style: u32,
            dpi: u32,
        ) -> i32;
        fn SetWindowPos(
            hwnd: *mut std::ffi::c_void,
            insert_after: *mut std::ffi::c_void,
            x: i32,
            y: i32,
            cx: i32,
            cy: i32,
            flags: u32,
        ) -> i32;
    }
    const GWL_STYLE: i32 = -16;
    const GWL_EXSTYLE: i32 = -20;
    const SWP_SHOWWINDOW: u32 = 0x0040;
    const SWP_NOZORDER: u32 = 0x0004;

    let hwnd = win_find_main_hwnd();
    if hwnd.is_null() {
        return false;
    }
    win_apply_flyout_chrome(hwnd);
    let Some([left, top, right, bottom]) = win_work_area() else {
        return false;
    };
    let dpi = unsafe { GetDpiForWindow(hwnd) }.max(96);
    let scale = dpi as f32 / 96.0;
    let client_w = (logical_w * scale).round().max(1.0) as i32;
    let client_h = (logical_h * scale).round().max(1.0) as i32;
    let style = unsafe { GetWindowLongPtrW(hwnd, GWL_STYLE) } as u32;
    let ex_style = unsafe { GetWindowLongPtrW(hwnd, GWL_EXSTYLE) } as u32;
    let mut frame = Rect {
        left: 0,
        top: 0,
        right: client_w,
        bottom: client_h,
    };
    unsafe {
        AdjustWindowRectExForDpi(&mut frame, style, 0, ex_style, dpi);
    }
    let mut w = frame.right - frame.left;
    let mut h = frame.bottom - frame.top;
    let work_w = (right - left).max(1);
    let work_h = (bottom - top).max(1);
    w = w.min(work_w.saturating_sub(margin_px * 2)).max(1);
    h = h.min(work_h.saturating_sub(margin_px * 2)).max(1);
    let x = (right - w - margin_px).max(left + margin_px);
    let y = (bottom - h - margin_px).max(top + margin_px);

    let mut cur = Rect {
        left: 0,
        top: 0,
        right: 0,
        bottom: 0,
    };
    if unsafe { GetWindowRect(hwnd, &mut cur) } != 0
        && cur.left == x
        && cur.top == y
        && cur.right - cur.left == w
        && cur.bottom - cur.top == h
    {
        return true;
    }
    let ok = unsafe {
        SetWindowPos(
            hwnd,
            std::ptr::null_mut(),
            x,
            y,
            w,
            h,
            SWP_SHOWWINDOW | SWP_NOZORDER,
        )
    };
    ok != 0
}

#[cfg(not(windows))]
fn win_work_area() -> Option<[i32; 4]> {
    None
}

fn mark_pixels(size: u32, alert: bool) -> Vec<u8> {
    let n = size as usize;
    let mut rgba = vec![0u8; n * n * 4];
    let s = size as f32;
    let samples = 3i32;
    let sample_n = (samples * samples) as f32;
    for y in 0..n {
        for x in 0..n {
            let mut red = 0.0f32;
            let mut green = 0.0f32;
            let mut blue = 0.0f32;
            let mut alpha = 0.0f32;
            for sy in 0..samples {
                for sx in 0..samples {
                    let px = x as f32 + (sx as f32 + 0.5) / samples as f32;
                    let py = y as f32 + (sy as f32 + 0.5) / samples as f32;
                    let nx = (px - s * 0.5) / s;
                    let ny = (py - s * 0.5) / s;
                    let disc = (nx * nx + ny * ny).sqrt() - 0.46;
                    let left = seg(nx, ny, 0.0, -0.30, -0.22, 0.28) - 0.058;
                    let right = seg(nx, ny, 0.0, -0.30, 0.22, 0.28) - 0.058;
                    let bar = seg(nx, ny, -0.105, 0.05, 0.105, 0.05) - 0.036;
                    let letter = left.min(right).min(bar);
                    let (sr, sg, sb, sa) = shade(disc, letter, alert, nx, ny, s);
                    red += sr;
                    green += sg;
                    blue += sb;
                    alpha += sa;
                }
            }
            let i = (y * n + x) * 4;
            rgba[i] = (red / sample_n).round() as u8;
            rgba[i + 1] = (green / sample_n).round() as u8;
            rgba[i + 2] = (blue / sample_n).round() as u8;
            rgba[i + 3] = (alpha / sample_n * 255.0).round() as u8;
        }
    }
    rgba
}

fn seg(px: f32, py: f32, ax: f32, ay: f32, bx: f32, by: f32) -> f32 {
    let abx = bx - ax;
    let aby = by - ay;
    let ab2 = abx * abx + aby * aby;
    let t = if ab2 == 0.0 {
        0.0
    } else {
        (((px - ax) * abx + (py - ay) * aby) / ab2).clamp(0.0, 1.0)
    };
    let dx = px - (ax + abx * t);
    let dy = py - (ay + aby * t);
    (dx * dx + dy * dy).sqrt()
}

fn shade(disc: f32, letter: f32, alert: bool, nx: f32, ny: f32, size: f32) -> (f32, f32, f32, f32) {
    let aa = 0.65 / size;
    let cover = |d: f32| (0.5 - d / aa).clamp(0.0, 1.0);
    let disc_c = cover(disc);
    let letter_c = cover(letter);
    let badge_c = if alert {
        let dx = nx - 0.30;
        let dy = ny + 0.30;
        cover((dx * dx + dy * dy).sqrt() - 0.105)
    } else {
        0.0
    };
    if disc_c <= 0.0 && badge_c <= 0.0 {
        return (0.0, 0.0, 0.0, 0.0);
    }
    let mut red = 240.0f32;
    let mut green = 140.0f32;
    let mut blue = 18.0f32;
    let mut alpha = disc_c;
    let ink = letter_c * disc_c;
    red += (255.0 - red) * ink;
    green += (255.0 - green) * ink;
    blue += (255.0 - blue) * ink;
    if badge_c > 0.0 {
        red += (197.0 - red) * badge_c;
        green += (52.0 - green) * badge_c;
        blue += (52.0 - blue) * badge_c;
        alpha += (1.0 - alpha) * badge_c;
    }
    (red, green, blue, alpha)
}

/// Deliver a companion notify without waiting for egui (window may be SW_HIDE).
fn deliver_alert_now(
    live: &LiveNotify,
    title: &str,
    body: &str,
    bot: &str,
    clicks: Sender<String>,
    labels: (&'static str, &'static str),
) {
    let instance = live
        .instance_url
        .lock()
        .map(|u| u.clone())
        .unwrap_or_default();
    let open = config::discussion_url(&instance, bot);
    let now_ms = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    let url = if open.is_empty() {
        instance.trim().trim_end_matches('/').to_string()
    } else {
        open.clone()
    };
    let item = InboxItem {
        id: format!("notify:{bot}:{now_ms}"),
        bot: bot.to_string(),
        label: bot.to_string(),
        kind: "notify".into(),
        title: title.to_string(),
        body: body.to_string(),
        url,
        created_at: format!("{now_ms:020}"),
        local: true,
    };
    if let Ok(mut q) = live.queued.lock() {
        q.push(item);
    }
    if live.badge.load(Ordering::Relaxed) {
        live.attention.store(true, Ordering::Relaxed);
    }
    let toast = live.toast.load(Ordering::Relaxed);
    let sound = live.sound.load(Ordering::Relaxed);
    let persist = live.persist.load(Ordering::Relaxed);
    if toast {
        let title = title.to_string();
        let body = body.to_string();
        thread::spawn(move || {
            let _ = show_toast(&title, &body, sound, persist, labels, open, clicks);
        });
    } else if sound {
        ding();
    }
}

fn show_toast(
    title: &str,
    body: &str,
    sound: bool,
    persist: bool,
    labels: (&str, &str),
    open: String,
    clicks: Sender<String>,
) -> Result<(), String> {
    let mut note = notify_rust::Notification::new();
    note.summary(title).body(body).appname("Autonomous");
    if sound {
        note.sound_name("Default");
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    note.action("default", labels.0);
    // Persistent: Windows maps Critical urgency to scenario="reminder" (stays until the
    // user acts; needs at least one button). Linux: Critical + no timeout. macOS: no-op.
    if persist {
        note.timeout(notify_rust::Timeout::Never);
        #[cfg(any(windows, all(unix, not(target_os = "macos"))))]
        note.urgency(notify_rust::Urgency::Critical);
        #[cfg(windows)]
        {
            note.action("open", labels.0);
            note.action("dismiss", labels.1);
        }
    }
    #[cfg(target_os = "macos")]
    let _ = labels;
    let handle = match note.show() {
        Ok(handle) => handle,
        Err(err) => {
            if sound {
                ding();
            }
            return Err(err.to_string());
        }
    };
    if open.is_empty() {
        return Ok(());
    }
    thread::spawn(move || {
        let _ = handle.wait_for_response(move |response: &notify_rust::NotificationResponse| {
            let open_clicked = match response {
                notify_rust::NotificationResponse::Action(key) => key == "open",
                _ => false,
            };
            if response.is_default_action() || open_clicked {
                // Don't wait for egui (may be SW_HIDE): open now, and enqueue for inbox cleanup.
                shell_open(&open);
                let _ = clicks.send(open.clone());
            }
        });
    });
    Ok(())
}

fn ding() {
    #[cfg(windows)]
    unsafe {
        #[link(name = "user32")]
        extern "system" {
            fn MessageBeep(kind: u32) -> i32;
        }
        MessageBeep(0x40);
    }
    #[cfg(target_os = "macos")]
    {
        let _ = std::process::Command::new("afplay")
            .arg("/System/Library/Sounds/Glass.aiff")
            .spawn();
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let _ = std::process::Command::new("paplay")
            .arg("/usr/share/sounds/freedesktop/stereo/message.oga")
            .spawn();
    }
}

fn open_url(config: &crate::config::Config, url: &str) {
    let mut focused = false;
    if let Some(bot) = config::discussion_bot(&config.instance_url, url) {
        if !config.device_token.is_empty() && api::focus_open(config, &bot).unwrap_or(false) {
            focused = focus_existing_page();
        }
    }
    // Always fall back to the browser — focus_open can report a tab while the
    // OS window search still fails (title mismatch), which looked like a dead button.
    if !focused {
        shell_open(url);
    }
}

#[cfg(windows)]
fn focus_existing_page() -> bool {
    #[link(name = "user32")]
    extern "system" {
        fn EnumWindows(
            cb: extern "system" fn(*mut std::ffi::c_void, isize) -> i32,
            lparam: isize,
        ) -> i32;
        fn GetWindowTextW(hwnd: *mut std::ffi::c_void, buf: *mut u16, max: i32) -> i32;
        fn IsWindowVisible(hwnd: *mut std::ffi::c_void) -> i32;
        fn SetForegroundWindow(hwnd: *mut std::ffi::c_void) -> i32;
        fn ShowWindow(hwnd: *mut std::ffi::c_void, cmd: i32) -> i32;
        fn BringWindowToTop(hwnd: *mut std::ffi::c_void) -> i32;
        fn GetWindowThreadProcessId(hwnd: *mut std::ffi::c_void, pid: *mut u32) -> u32;
        fn GetCurrentThreadId() -> u32;
        fn AttachThreadInput(from: u32, to: u32, attach: i32) -> i32;
    }
    extern "system" fn each(hwnd: *mut std::ffi::c_void, lparam: isize) -> i32 {
        unsafe {
            if IsWindowVisible(hwnd) == 0 {
                return 1;
            }
            let mut buf = [0u16; 512];
            let n = GetWindowTextW(hwnd, buf.as_mut_ptr(), buf.len() as i32);
            if n <= 0 {
                return 1;
            }
            let title = String::from_utf16_lossy(&buf[..n as usize]);
            if title.contains("\u{00b7} Autonomous") {
                *(lparam as *mut *mut std::ffi::c_void) = hwnd;
                return 0;
            }
            1
        }
    }
    unsafe {
        let mut found: *mut std::ffi::c_void = std::ptr::null_mut();
        EnumWindows(each, &mut found as *mut _ as isize);
        if found.is_null() {
            return false;
        }
        ShowWindow(found, 9);
        let target = GetWindowThreadProcessId(found, std::ptr::null_mut());
        let mine = GetCurrentThreadId();
        AttachThreadInput(mine, target, 1);
        BringWindowToTop(found);
        SetForegroundWindow(found);
        AttachThreadInput(mine, target, 0);
        true
    }
}

#[cfg(not(windows))]
fn focus_existing_page() -> bool {
    false
}

fn shell_open(url: &str) {
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        use std::os::windows::process::CommandExt;
        // ShellExecuteW is more reliable than `cmd /C start` for GUI-subsystem apps.
        #[link(name = "shell32")]
        extern "system" {
            fn ShellExecuteW(
                hwnd: *mut std::ffi::c_void,
                op: *const u16,
                file: *const u16,
                params: *const u16,
                dir: *const u16,
                show: i32,
            ) -> isize;
        }
        let wide = |s: &str| -> Vec<u16> {
            std::ffi::OsStr::new(s)
                .encode_wide()
                .chain(std::iter::once(0))
                .collect()
        };
        let op = wide("open");
        let file = wide(url);
        let rc = unsafe {
            ShellExecuteW(
                std::ptr::null_mut(),
                op.as_ptr(),
                file.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                1,
            )
        };
        if rc as usize > 32 {
            return;
        }
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let _ = std::process::Command::new("cmd")
            .args(["/C", "start", "", url])
            .creation_flags(CREATE_NO_WINDOW)
            .spawn();
    }
    #[cfg(target_os = "macos")]
    {
        let _ = std::process::Command::new("open").arg(url).spawn();
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let _ = std::process::Command::new("xdg-open").arg(url).spawn();
    }
}

fn apply_theme(ctx: &egui::Context) {
    let mut style = (*ctx.style()).clone();
    style.spacing.item_spacing = egui::vec2(8.0, 10.0);
    style.spacing.button_padding = egui::vec2(14.0, 8.0);
    style.text_styles.insert(
        egui::TextStyle::Body,
        egui::FontId::new(15.0, egui::FontFamily::Proportional),
    );
    style.text_styles.insert(
        egui::TextStyle::Button,
        egui::FontId::new(15.0, egui::FontFamily::Proportional),
    );
    style.text_styles.insert(
        egui::TextStyle::Monospace,
        egui::FontId::new(28.0, egui::FontFamily::Monospace),
    );
    let mut visuals = egui::Visuals::light();
    visuals.window_fill = CANVAS;
    visuals.panel_fill = CANVAS;
    visuals.extreme_bg_color = PAPER;
    visuals.faint_bg_color = CANVAS;
    visuals.widgets.noninteractive.fg_stroke.color = INK;
    visuals.widgets.noninteractive.bg_stroke = egui::Stroke::new(1.0_f32, LINE);
    let radius = egui::CornerRadius::same(10);
    for widget in [
        &mut visuals.widgets.noninteractive,
        &mut visuals.widgets.inactive,
        &mut visuals.widgets.hovered,
        &mut visuals.widgets.active,
        &mut visuals.widgets.open,
    ] {
        widget.corner_radius = radius;
    }
    visuals.widgets.inactive.bg_fill = PAPER;
    visuals.widgets.inactive.weak_bg_fill = CANVAS;
    visuals.widgets.inactive.fg_stroke.color = INK;
    visuals.widgets.hovered.bg_fill = egui::Color32::from_rgb(255, 244, 230);
    visuals.widgets.hovered.weak_bg_fill = egui::Color32::from_rgb(255, 244, 230);
    visuals.selection.bg_fill = ACCENT;
    visuals.selection.stroke.color = PAPER;
    visuals.hyperlink_color = ACCENT;
    style.visuals = visuals;
    ctx.set_style(style);
}

fn card_frame() -> egui::Frame {
    egui::Frame::default()
        .fill(PAPER)
        .stroke(egui::Stroke::new(1.0_f32, LINE))
        .corner_radius(egui::CornerRadius::same(16))
        .inner_margin(egui::Margin::same(18))
}

fn show_card(ui: &mut egui::Ui, add: impl FnOnce(&mut egui::Ui)) {
    card_frame().show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        add(ui);
    });
}

enum Btn {
    Primary,
    Normal,
    Danger,
}

fn web_button(ui: &mut egui::Ui, label: &str, kind: Btn, width: Option<f32>) -> egui::Response {
    let font = egui::FontId::new(14.0, egui::FontFamily::Proportional);
    let galley = ui
        .painter()
        .layout_no_wrap(label.to_owned(), font.clone(), INK);
    let width = width.unwrap_or_else(|| galley.size().x + 22.0);
    let (rect, response) = ui.allocate_exact_size(egui::vec2(width, 34.0), egui::Sense::click());
    let hovered = response.hovered();
    let (fill, text, stroke) = match kind {
        Btn::Primary => (
            if hovered {
                egui::Color32::from_rgb(221, 125, 11)
            } else {
                ACCENT
            },
            PAPER,
            egui::Stroke::NONE,
        ),
        Btn::Normal => (
            if hovered { CANVAS } else { PAPER },
            INK,
            egui::Stroke::new(1.0_f32, LINE),
        ),
        Btn::Danger => (
            if hovered {
                egui::Color32::from_rgb(253, 242, 242)
            } else {
                PAPER
            },
            DANGER,
            egui::Stroke::new(1.0_f32, egui::Color32::from_rgb(240, 201, 201)),
        ),
    };
    ui.painter().rect(
        rect,
        egui::CornerRadius::same(8),
        fill,
        stroke,
        egui::StrokeKind::Inside,
    );
    ui.painter().text(
        rect.center(),
        egui::Align2::CENTER_CENTER,
        label,
        font,
        text,
    );
    response
}

impl eframe::App for CompanionApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        ctx.request_repaint_after(Duration::from_millis(200));
        self.live.sync_from(&self.config);
        self.drain_pair();
        self.drain_status();
        self.merge_bridged_alerts();
        self.drain_pending();
        self.drain_clicks();
        self.tick_blink();
        self.drain_tray(ctx);
        self.drain_update_ui();
        self.maybe_auto_check_update();
        if self.hide_to_tray || self.tray_hide_left > 0 {
            self.hide_to_tray = false;
            #[cfg(windows)]
            {
                if win_hide_main_window() {
                    self.tray_hide_left = 0;
                } else if self.tray_hide_left > 0 {
                    self.tray_hide_left = self.tray_hide_left.saturating_sub(1);
                }
            }
            #[cfg(not(windows))]
            {
                ctx.send_viewport_cmd(egui::ViewportCommand::Visible(false));
                self.tray_hide_left = 0;
            }
        }
        if ctx.input(|i| i.viewport().close_requested()) {
            if self.quit {
                self.request_quit();
            } else if !self.config.device_token.is_empty() {
                // Paired: X hides to tray. Avoid egui Visible(false) on Windows —
                // it freezes the event loop so tray Open never comes back.
                ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose);
                #[cfg(windows)]
                {
                    win_hide_main_window();
                }
                #[cfg(not(windows))]
                {
                    ctx.send_viewport_cmd(egui::ViewportCommand::Visible(false));
                }
            }
        }
        // Flyout: snap back if the user drags the title bar (no-op when already pinned).
        #[cfg(windows)]
        if self.window_mode == WindowMode::Flyout {
            let _ = win_pin_flyout_bottom_right(FLYOUT_W, FLYOUT_H, 12);
        }
        egui::CentralPanel::default().show(ctx, |ui| {
            if self.window_mode == WindowMode::Flyout {
                ui.add_space(8.0);
                self.ui_flyout(ui);
                return;
            }
            // Settings content (MCP list, save/forget, …) routinely exceeds the
            // fixed window height — without a ScrollArea the lower buttons are
            // unreachable.
            egui::ScrollArea::vertical()
                .auto_shrink([false, false])
                .id_salt("companion_settings_scroll")
                .show(ui, |ui| {
                    let width = ui.available_width().min(440.0);
                    let spare = (ui.available_width() - width).max(0.0) / 2.0;
                    ui.horizontal(|ui| {
                        ui.add_space(spare);
                        ui.vertical(|ui| {
                            ui.set_width(width);
                            ui.add_space(8.0);
                            self.header(ui);
                            ui.add_space(16.0);
                            if !self.error.is_empty() {
                                self.error_banner(ui);
                                ui.add_space(12.0);
                            }
                            match self.step {
                                Step::Url => self.ui_url(ui),
                                Step::Code => self.ui_code(ui),
                                Step::Run => self.ui_run(ui),
                            }
                            ui.add_space(16.0);
                        });
                    });
                });
        });
    }
}

impl CompanionApp {
    fn header(&self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            let (rect, _) = ui.allocate_exact_size(egui::vec2(36.0, 36.0), egui::Sense::hover());
            ui.painter().circle_filled(rect.center(), 18.0, ACCENT);
            ui.painter().text(
                rect.center(),
                egui::Align2::CENTER_CENTER,
                "A",
                egui::FontId::new(18.0, egui::FontFamily::Proportional),
                PAPER,
            );
            ui.vertical(|ui| {
                ui.label(
                    egui::RichText::new(self.texts.kicker)
                        .size(11.0)
                        .color(MUTED)
                        .strong(),
                );
                ui.label(egui::RichText::new(self.texts.title).size(22.0).strong().color(INK));
                ui.label(
                    egui::RichText::new(format!(
                        "v{}",
                        crate::version::autonomous_version()
                    ))
                    .size(13.0)
                    .color(MUTED),
                );
            });
        });
        ui.add_space(14.0);
        let current = match self.step {
            Step::Url => 0,
            Step::Code => 1,
            Step::Run => 2,
        };
        ui.columns(3, |cols| {
            for (index, col) in cols.iter_mut().enumerate() {
                let on = index <= current;
                let (rect, _) =
                    col.allocate_exact_size(egui::vec2(col.available_width(), 4.0), egui::Sense::hover());
                col.painter()
                    .rect_filled(rect, 2.0, if on { ACCENT } else { LINE });
                col.add_space(6.0);
                col.label(
                    egui::RichText::new(self.texts.steps[index])
                        .size(12.0)
                        .color(if index == current { INK } else { MUTED }),
                );
            }
        });
    }

    fn error_banner(&self, ui: &mut egui::Ui) {
        egui::Frame::default()
            .fill(egui::Color32::from_rgb(253, 242, 242))
            .stroke(egui::Stroke::new(1.0_f32, DANGER))
            .corner_radius(egui::CornerRadius::same(12))
            .inner_margin(egui::Margin::same(12))
            .show(ui, |ui| {
                ui.label(egui::RichText::new(&self.error).color(DANGER));
            });
    }

    fn primary(&self, ui: &mut egui::Ui, label: &str) -> egui::Response {
        web_button(ui, label, Btn::Primary, Some(ui.available_width()))
    }

    fn field(ui: &mut egui::Ui, label: &str, value: &mut String) {
        ui.label(egui::RichText::new(label).size(13.0).strong().color(INK));
        ui.add(
            egui::TextEdit::singleline(value)
                .desired_width(f32::INFINITY)
                .margin(egui::Margin::symmetric(10, 8)),
        );
    }

    fn ui_url(&mut self, ui: &mut egui::Ui) {
        ui.label(egui::RichText::new(self.texts.url_lead).color(MUTED));
        ui.add_space(8.0);
        show_card(ui, |ui| {
            Self::field(ui, self.texts.url, &mut self.config.instance_url);
            ui.add_space(8.0);
            Self::field(ui, self.texts.name, &mut self.name);
        });
        ui.add_space(16.0);
        if self.primary(ui, self.texts.next).clicked() {
            self.begin_pair();
        }
    }

    fn ui_code(&mut self, ui: &mut egui::Ui) {
        ui.label(egui::RichText::new(self.texts.code_hint).color(MUTED));
        ui.add_space(8.0);
        let code = if self.note.is_empty() {
            "····".to_string()
        } else {
            self.note.clone()
        };
        show_card(ui, |ui| {
            ui.vertical_centered(|ui| {
                ui.add_space(8.0);
                ui.label(
                    egui::RichText::new(code)
                        .size(40.0)
                        .monospace()
                        .strong()
                        .color(INK),
                );
                ui.add_space(8.0);
                ui.label(egui::RichText::new(self.texts.waiting).color(MUTED));
            });
        });
    }

    fn ui_pending_inbox(&mut self, ui: &mut egui::Ui) {
        let items = self.inbox_items();
        // No section title — just the notification cards, or a centered empty line.
        if items.is_empty() {
            ui.vertical_centered(|ui| {
                ui.label(
                    egui::RichText::new(self.texts.pending_empty)
                        .color(MUTED)
                        .size(13.0),
                );
            });
            return;
        }
        let mut open_id: Option<String> = None;
        for item in &items {
            // Line 1 = bot name only; line 2 = the payload (notify message, or wait prompt).
            let head = if !item.label.is_empty() {
                item.label.clone()
            } else if !item.bot.is_empty() {
                item.bot.clone()
            } else {
                self.kind_label(&item.kind).to_string()
            };
            let body = inbox_card_body(item);
            // Whole card opens the conversation (reuse hub tab via focus_open).
            let id = ui.id().with(("inbox", item.id.as_str()));
            let hovered = ui.ctx().read_response(id).is_some_and(|r| r.hovered());
            let frame = egui::Frame::default()
                .fill(if hovered {
                    egui::Color32::from_rgb(255, 244, 230)
                } else {
                    PAPER
                })
                .stroke(egui::Stroke::new(
                    1.0_f32,
                    if hovered { ACCENT } else { LINE },
                ))
                .corner_radius(egui::CornerRadius::same(10))
                .inner_margin(egui::Margin::symmetric(12, 10));
            let inner = frame.show(ui, |ui| {
                ui.set_width(ui.available_width());
                ui.label(egui::RichText::new(head).strong().color(INK).size(14.0));
                if !body.is_empty() {
                    ui.label(egui::RichText::new(body).color(MUTED).size(13.0));
                }
            });
            let response = ui
                .interact(inner.response.rect, id, egui::Sense::click())
                .on_hover_text(self.texts.pending_open);
            if response.hovered() {
                ui.ctx().set_cursor_icon(egui::CursorIcon::PointingHand);
            }
            if response.clicked() {
                open_id = Some(item.id.clone());
            }
            ui.add_space(8.0);
        }
        if let Some(id) = open_id {
            if let Some(item) = items.into_iter().find(|i| i.id == id) {
                self.open_inbox_item(&item);
            }
        }
    }

    fn ui_flyout(&mut self, ui: &mut egui::Ui) {
        // Title bar already shows the A icon — no in-panel brand row.
        let bottom_h = 42.0_f32;
        let top_h = (ui.available_height() - bottom_h).max(80.0);
        let empty = self.inbox_items().is_empty();
        if empty {
            let (rect, _) =
                ui.allocate_exact_size(egui::vec2(ui.available_width(), top_h), egui::Sense::hover());
            ui.painter().text(
                rect.center(),
                egui::Align2::CENTER_CENTER,
                self.texts.pending_empty,
                egui::FontId::proportional(13.0),
                MUTED,
            );
        } else {
            ui.allocate_ui_with_layout(
                egui::vec2(ui.available_width(), top_h),
                egui::Layout::top_down(egui::Align::Min),
                |ui| {
                    egui::ScrollArea::vertical()
                        .auto_shrink([false, false])
                        .show(ui, |ui| {
                            self.ui_pending_inbox(ui);
                        });
                },
            );
        }
        ui.with_layout(egui::Layout::bottom_up(egui::Align::Center), |ui| {
            ui.set_width(ui.available_width());
            if web_button(ui, self.texts.open, Btn::Normal, Some(ui.available_width())).clicked() {
                self.window_mode = WindowMode::Settings;
                self.place_settings(ui.ctx());
            }
        });
    }

    fn ui_run(&mut self, ui: &mut egui::Ui) {
        show_card(ui, |ui| {
            self.ui_pending_inbox(ui);
        });
        ui.add_space(12.0);
        show_card(ui, |ui| {
            ui.horizontal(|ui| {
                let (rect, _) = ui.allocate_exact_size(egui::vec2(12.0, 12.0), egui::Sense::hover());
                ui.painter()
                    .circle_filled(rect.center(), 6.0, if self.online { OK } else { MUTED });
                let status = if self.online {
                    self.texts.connected
                } else {
                    self.texts.disconnected
                };
                ui.label(egui::RichText::new(status).strong().color(INK));
            });
            if !self.note.is_empty() && self.note != self.texts.connected {
                ui.label(egui::RichText::new(&self.note).color(MUTED).size(13.0));
            }
            ui.add_space(8.0);
            let mut prefs = false;
            ui.label(egui::RichText::new(self.texts.notify_title).strong().color(INK));
            if ui
                .checkbox(&mut self.config.notify_badge, self.texts.notify_badge)
                .changed()
            {
                prefs = true;
            }
            if ui
                .checkbox(&mut self.config.notify_toast, self.texts.notify_toast)
                .changed()
            {
                prefs = true;
            }
            if ui
                .checkbox(&mut self.config.notify_sound, self.texts.notify_sound)
                .changed()
            {
                prefs = true;
            }
            if ui
                .checkbox(&mut self.config.persistent_notifications, self.texts.notify_persist)
                .changed()
            {
                prefs = true;
            }
            ui.label(egui::RichText::new(self.texts.notify_persist_help).color(MUTED).size(13.0));
            ui.add_space(8.0);
            if web_button(ui, self.texts.notify_test, Btn::Normal, Some(ui.available_width()))
                .clicked()
            {
                self.test_notification();
            }
            if prefs {
                let _ = config::save(&self.config);
            }
        });
        ui.add_space(12.0);
        self.ui_update_card(ui);
        self.launch_row(ui);
        ui.add_space(12.0);
        self.mcp_editor(ui);
        ui.add_space(8.0);
        ui.horizontal(|ui| {
            let gap = ui.spacing().item_spacing.x;
            let width = ((ui.available_width() - gap) / 2.0).max(40.0);
            if web_button(ui, self.texts.save, Btn::Normal, Some(width)).clicked() {
                let _ = config::save(&self.config);
                if let Some(tx) = &self.cmd_tx {
                    let _ = tx.send(Command::Mcp(self.config.mcp.clone()));
                }
            }
            if web_button(ui, self.texts.forget, Btn::Danger, Some(width)).clicked() {
                self.forget();
            }
        });
    }

    fn mcp_editor(&mut self, ui: &mut egui::Ui) {
        show_card(ui, |ui| {
            ui.label(egui::RichText::new(self.texts.mcp).strong().color(INK));
            ui.add_space(6.0);
            if self.config.mcp.is_empty() {
                ui.label(egui::RichText::new(self.texts.mcp_empty).color(MUTED));
            }
            let mut remove = None;
            for (index, server) in self.config.mcp.iter_mut().enumerate() {
                ui.add_space(8.0);
                ui.separator();
                ui.add_space(6.0);
                Self::field(ui, self.texts.mcp_name, &mut server.name);
                Self::field(ui, self.texts.mcp_cmd, &mut server.command);
                Self::field(ui, self.texts.mcp_args, &mut server.args);
                if web_button(ui, self.texts.remove, Btn::Normal, None).clicked() {
                    remove = Some(index);
                }
            }
            if let Some(index) = remove {
                self.config.mcp.remove(index);
            }
            ui.add_space(8.0);
            if web_button(ui, self.texts.add, Btn::Normal, None).clicked() {
                self.config.mcp.push(McpServer {
                    name: String::new(),
                    command: String::new(),
                    args: String::new(),
                });
            }
        });
    }
}

fn start_hidden_from_args() -> bool {
    std::env::args().skip(1).any(|a| {
        a == autostart::TRAY_FLAG || a == "--hidden" || a == "-tray"
    })
}

pub fn run() {
    let start_hidden = start_hidden_from_args();
    // Off-screen until the first-frame SW_HIDE / Visible(false) — avoids a
    // settings flash when launched from sign-in Startup.
    let mut viewport = egui::ViewportBuilder::default()
        .with_inner_size([480.0, 680.0])
        .with_min_inner_size([420.0, 560.0])
        .with_icon(std::sync::Arc::new(egui::IconData {
            rgba: mark_pixels(WINDOW_ICON, false),
            width: WINDOW_ICON,
            height: WINDOW_ICON,
        }));
    if start_hidden {
        viewport = viewport.with_position([-32000.0, -32000.0]);
    }
    let native = eframe::NativeOptions {
        viewport,
        ..Default::default()
    };
    let _ = eframe::run_native(
        WINDOW_TITLE,
        native,
        Box::new(move |cc| {
            apply_theme(&cc.egui_ctx);
            Ok(Box::new(CompanionApp::new(
                cc.egui_ctx.clone(),
                start_hidden,
            )))
        }),
    );
}
