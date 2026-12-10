//! Flyout inbox card text (no GUI deps).

/// Second line of a flyout card: notify = message only; wait = prompt text.
pub fn card_body(
    kind: &str,
    local: bool,
    title: &str,
    body: &str,
    label: &str,
    bot: &str,
) -> String {
    let title_is_bot = (!label.is_empty() && title == label) || (!bot.is_empty() && title == bot);
    if local || kind == "notify" {
        if !body.is_empty() {
            return body.to_string();
        }
        if !title.is_empty() && !title_is_bot {
            return title.to_string();
        }
        return String::new();
    }
    if !body.is_empty() {
        if title.is_empty() || title_is_bot {
            return body.to_string();
        }
        return format!("{title} — {body}");
    }
    if title_is_bot {
        String::new()
    } else {
        title.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::card_body;

    #[test]
    fn notify_shows_message_not_title_dash_body() {
        let text = card_body(
            "notify",
            true,
            "notif-bot-3",
            "C'est @notif-bot-3, 4e notification à la demande de l'utilisateur.",
            "notif-bot-3",
            "notif-bot-3",
        );
        assert_eq!(
            text,
            "C'est @notif-bot-3, 4e notification à la demande de l'utilisateur."
        );
    }

    #[test]
    fn notify_skips_title_when_it_is_the_bot_name() {
        assert!(card_body("notify", true, "ada", "", "ada", "ada").is_empty());
    }

    #[test]
    fn notify_falls_back_to_title() {
        assert_eq!(
            card_body("notify", true, "Mail reçu", "", "ada", "ada"),
            "Mail reçu"
        );
    }

    #[test]
    fn wait_keeps_title_and_body() {
        assert_eq!(
            card_body("approval_request", false, "OK?", "Supprimer le bot", "mgr", "mgr"),
            "OK? — Supprimer le bot"
        );
    }
}
