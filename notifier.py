"""
Telegram Bot notifikační modul pro Bazos Scraper & AI Evaluator.
Zajišťuje odesílání strukturovaných zpráv o výhodných inzerátech přes Telegram Bot API.
"""

import html
import logging
import threading
import time
from typing import Dict, Any, List, Optional
import requests

from config import config

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """Správce Telegram Bot notifikací s podporou formátování HTML a obrázků."""

    def __init__(self, bot_token: str, chat_id: str):
        self.bot_token = (bot_token or "").strip()
        self.chat_id = (chat_id or "").strip()
        self.api_base = f"https://api.telegram.org/bot{self.bot_token}"
        self.groq_evaluator = None
        self.pending_drafts: Dict[str, str] = {}
        self.pending_offer_urls: Dict[str, str] = {}
        self._polling_thread: Optional[threading.Thread] = None
        self._stop_polling = threading.Event()

        # Detekce platných přihlašovacích údajů
        self.is_configured = bool(
            self.bot_token
            and self.chat_id
            and "your_telegram" not in self.bot_token.lower()
            and "your_telegram" not in self.chat_id.lower()
        )

        if not self.is_configured:
            logger.warning(
                "TelegramNotifier: Chybí TELEGRAM_BOT_TOKEN nebo TELEGRAM_CHAT_ID. "
                "Notifikace se budou simulovaně vypisovat do konzole."
            )

    def build_inline_keyboard(self, rows: List[List[Dict[str, str]]]) -> Dict[str, Any]:
        """Vytvoří reply_markup pro Telegram inline keyboard."""
        return {"inline_keyboard": rows}

    def get_updates(self, offset: int = 0, timeout: int = 10) -> List[Dict[str, Any]]:
        """Načte poslední Telegram updates pro callback polling."""
        if not self.is_configured:
            return []

        try:
            resp = requests.get(
                f"{self.api_base}/getUpdates",
                params={"offset": offset, "timeout": timeout, "allowed_updates": ["callback_query"]},
                timeout=timeout + 5,
            )
            data = resp.json()
            if not data.get("ok"):
                logger.warning(f"Telegram getUpdates selhalo: {data.get('description')}")
                return []
            return data.get("result", [])
        except Exception as exc:
            logger.warning(f"Telegram getUpdates error: {exc}")
            return []

    def answer_callback_query(self, callback_id: str, text: str = "", show_alert: bool = False) -> bool:
        """Odpoví na Telegram callback query."""
        if not self.is_configured or not callback_id:
            return False
        try:
            resp = requests.post(
                f"{self.api_base}/answerCallbackQuery",
                json={"callback_query_id": callback_id, "text": text, "show_alert": show_alert},
                timeout=10,
            )
            return resp.json().get("ok", False)
        except Exception as exc:
            logger.warning(f"Telegram callback answer failed: {exc}")
            return False

    def start_callback_polling(self, interval_seconds: float = 2.0) -> None:
        """Spouští jednoduchý polling callback queries v pozadí."""
        if not self.is_configured or self._polling_thread and self._polling_thread.is_alive():
            return

        self._stop_polling.clear()

        def _worker() -> None:
            offset = 0
            while not self._stop_polling.is_set():
                try:
                    updates = self.get_updates(offset=offset)
                    for update in updates:
                        update_id = update.get("update_id")
                        if update_id is not None:
                            offset = max(offset, int(update_id) + 1)
                        self.handle_callback_query(update)
                except Exception as exc:
                    logger.warning(f"Telegram callback polling failed: {exc}")
                time.sleep(interval_seconds)

        self._polling_thread = threading.Thread(target=_worker, daemon=True, name="TelegramCallbackPoller")
        self._polling_thread.start()

    def stop_callback_polling(self) -> None:
        """Zastaví polling callback query."""
        self._stop_polling.set()

    def handle_callback_query(self, update: Dict[str, Any]) -> bool:
        """Zpracuje Telegram callback query pro draft a potvrzení odeslání."""
        callback = update.get("callback_query")
        if not callback:
            return False

        callback_data = str(callback.get("data", ""))
        callback_id = str(callback.get("id", ""))
        message = callback.get("message", {})
        chat_id = message.get("chat", {}).get("id")
        message_id = message.get("message_id")
        if not callback_data:
            return False

        if callback_data.startswith("draft:"):
            ad_id = callback_data.split(":", 1)[1]
            if not ad_id:
                return False
            draft = self.pending_drafts.get(ad_id)
            if not draft and self.groq_evaluator:
                try:
                    from scraper import BazosScraper
                    ad_url = self.pending_offer_urls.get(ad_id, "")
                    ad_title = callback.get("message", {}).get("text", "")
                    ad_title = ad_title.split("\n", 1)[0].replace("🎯", "").strip() or "inzerát"
                    draft = self.groq_evaluator.generate_negotiation_draft(ad_title, "Cena dle inzerátu", ad_url)
                except Exception as exc:
                    logger.warning(f"Draft generation from callback failed: {exc}")
                    draft = "Dobrý den, zajímá mě tento inzerát. Prosím, napište mi prosím více informací o stavu a případných závadách. Pokud bude vše v pořádku, rád bych se domluvil na mírně nižší ceně."
            if not draft:
                draft = "Dobrý den, zajímá mě tento inzerát. Prosím, napište mi více informací o stavu a případných vadách. Pokud bude vše v pořádku, rád bych se domluvil na mírně nižší ceně."
            self.pending_drafts[ad_id] = draft
            self.answer_callback_query(callback_id, "Návrh zprávy byl připraven.")
            reply_text = (
                "🤝 <b>Navržená zpráva pro prodejce</b>\n\n"
                f"{html.escape(draft)}\n\n"
                "Pokud je text v pořádku, potvrďte odeslání."
            )
            keyboard = self.build_inline_keyboard([
                [
                    {"text": "✅ Odeslat prodejci", "callback_data": f"send_offer:{ad_id}"},
                    {"text": "❌ Zrušit", "callback_data": f"cancel:{ad_id}"},
                ]
            ])
            self.send_message(reply_text, parse_mode="HTML", reply_markup=keyboard)
            return True

        if callback_data.startswith("send_offer:"):
            ad_id = callback_data.split(":", 1)[1]
            draft = self.pending_drafts.get(ad_id, "")
            url = self.pending_offer_urls.get(ad_id, "")
            if not draft or not url:
                self.answer_callback_query(callback_id, "Chybí data pro odeslání.", show_alert=True)
                return False

            from scraper import submit_bazos_contact_form
            success = submit_bazos_contact_form(url, draft)
            if success:
                self.answer_callback_query(callback_id, "Zpráva byla odeslána prodejci.")
                self.send_message("✅ <b>Kontakt s prodejcem byl úspěšně odeslán.</b>", parse_mode="HTML")
            else:
                self.answer_callback_query(callback_id, "Odeslání se nezdařilo. Zkuste to znovu.", show_alert=True)
                self.send_message("⚠️ <b>Odeslání zprávy se nezdařilo.</b> Zkontrolujte URL inzerátu nebo formulář na Bazoš.cz.", parse_mode="HTML")
            return True

        if callback_data.startswith("cancel:"):
            self.answer_callback_query(callback_id, "Zrušeno.")
            return True

        return False

    def test_connection(self) -> bool:
        """Ověří spojení s Telegram Bot API pomocí metody getMe."""
        if not self.is_configured:
            return False
        try:
            resp = requests.get(f"{self.api_base}/getMe", timeout=10)
            data = resp.json()
            if data.get("ok"):
                bot_user = data.get("result", {}).get("username", "BazosBot")
                logger.info(f"Telegram Bot úspěšně připojen jako @{bot_user}!")
                return True
            else:
                logger.error(f"Telegram getMe selhalo: {data.get('description')}")
                return False
        except Exception as e:
            logger.error(f"Chyba při testování Telegram spojení: {e}")
            return False

    def send_message(self, text: str, parse_mode: str = "HTML", reply_markup: Optional[Dict[str, Any]] = None) -> bool:
        """Odešle textovou zprávu (HTML nebo plain text) do zadaného Telegram chatu."""
        if not self.is_configured:
            logger.info(f"\n[SIMULACE TELEGRAM ZPRÁVY]\n{text}\n{'-'*50}")
            return True

        url = f"{self.api_base}/sendMessage"
        safe_text = text if len(text) <= 4000 else text[:3990] + "\n\n<i>[Zkráceno]</i>"
        payload = {
            "chat_id": self.chat_id,
            "text": safe_text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": False,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        try:
            resp = requests.post(url, json=payload, timeout=15)
            data = resp.json()
            if not data.get("ok"):
                logger.error(f"Telegram sendMessage selhalo: {data.get('description')}")
                return False
            return True
        except Exception as e:
            logger.error(f"Chyba při odesílání Telegram zprávy: {e}")
            return False

    def send_deal_alert(self, ad: Dict[str, Any], evaluation: Dict[str, Any], target_name: Optional[str] = None) -> bool:
        """
        Zformátuje a odešle upozornění na vysoce hodnocený inzerát (score >= 8/10).
        Pokud je k dispozici obrázek, odešle jej přes sendPhoto s popiskem.
        Při selhání nebo absenci obrázku odešle standardní HTML zprávu.
        """
        score = evaluation.get("score", 0)
        stars = "⭐️" * max(1, min(5, (score // 2) + (1 if score % 2 else 0)))

        title = html.escape(ad.get("title", "Bez názvu"))
        url = ad.get("url", "")
        price_str = html.escape(ad.get("price_str", "Neuvedena"))
        location = html.escape(ad.get("location", "Neuvedena"))
        date = html.escape(ad.get("date", ""))
        summary = html.escape(evaluation.get("summary", ""))
        fair_price = html.escape(str(evaluation.get("estimated_fair_price", "N/A")))
        category_header = f"🏷️ <b>Hledání:</b> {html.escape(target_name)}\n" if target_name else ""

        # Formátování výhod
        pros = evaluation.get("pros", [])
        pros_text = ""
        if pros:
            pros_text = "\n<b>✅ Výhody:</b>\n" + "\n".join(f"• {html.escape(str(p))}" for p in pros[:4])

        # Formátování rizik a nevýhod
        cons = evaluation.get("cons", [])
        cons_text = ""
        if cons:
            cons_text = "\n<b>⚠️ Rizika / Nevýhody:</b>\n" + "\n".join(f"• {html.escape(str(c))}" for c in cons[:3])

        caption = (
            f"🎯 <b>NALEZEN VÝHODNÝ INZERÁT ({score}/10)</b> {stars}\n"
            f"{category_header}\n"
            f"📌 <b><a href=\"{url}\">{title}</a></b>\n"
            f"💰 <b>Cena:</b> {price_str} <i>(Odhad férové ceny: {fair_price})</i>\n"
            f"📍 <b>Lokalita:</b> {location}\n"
            f"🗓 <b>Datum:</b> {date}\n\n"
            f"💡 <b>Hodnocení AI:</b>\n{summary}\n"
            f"{pros_text}"
            f"{cons_text}\n\n"
            f"🔗 <a href=\"{url}\">Otevřít inzerát na Bazoš.cz</a>"
        )

        image_url = ad.get("image_url")
        ad_id = str(ad.get("id") or "")
        if ad_id:
            self.pending_offer_urls[ad_id] = str(ad.get("url") or "")
            if self.groq_evaluator:
                try:
                    self.pending_drafts[ad_id] = self.groq_evaluator.generate_negotiation_draft(
                        ad.get("title", "inzerát"),
                        ad.get("price_str", ad.get("price", "")),
                        ad.get("description", ""),
                    )
                except Exception as exc:
                    logger.warning(f"Negotiation draft generation failed for alert {ad_id}: {exc}")

        keyboard = self.build_inline_keyboard([
            [{"text": "🤝 Vygenerovat zprávu", "callback_data": f"draft:{ad_id}"}] if ad_id else []
        ]) if ad_id else None

        # Pokus o odeslání s fotografií
        if self.is_configured and image_url and image_url.startswith("http"):
            send_photo_url = f"{self.api_base}/sendPhoto"
            photo_caption = caption if len(caption) <= 1000 else caption[:995] + "..."
            payload = {
                "chat_id": self.chat_id,
                "photo": image_url,
                "caption": photo_caption,
                "parse_mode": "HTML",
            }
            if keyboard is not None:
                payload["reply_markup"] = keyboard
            try:
                resp = requests.post(send_photo_url, json=payload, timeout=15)
                data = resp.json()
                if data.get("ok"):
                    logger.info(f"Odeslána foto notifikace pro inzerát {ad.get('id')}.")
                    return True
                else:
                    logger.warning(
                        f"Telegram sendPhoto selhalo ({data.get('description')}). "
                        "Přepínám na textovou zprávu..."
                    )
            except Exception as e:
                logger.warning(f"sendPhoto vyvolalo výjimku: {e}. Přepínám na sendMessage...")

        # Záložní odeslání textové zprávy
        return self.send_message(caption, reply_markup=keyboard)

    def send_startup_notification(
        self,
        search_queries: Optional[List[str]] = None,
        excluded_keywords: Optional[List[str]] = None,
        user_query: str = "",
        active_start_hour: Optional[int] = None,
        active_end_hour: Optional[int] = None,
        targets: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        """Odešle uvítací potvrzovací zprávu při startu monitoringu."""
        if targets:
            active_list = [t for t in targets if t.get("is_active", True)]
            targets_text = "\n".join(
                f"• <b>{html.escape(t.get('name', 'Hledání'))}</b> ({t.get('min_price') or 0} - {t.get('max_price') or 'bez limitu'} Kč)"
                for t in active_list
            )
            targets_info = f"🎯 <b>Aktivní sledovaná hledání ({len(active_list)}):</b>\n{targets_text}\n\n"
        else:
            queries_str = ", ".join(f"<code>{html.escape(q)}</code>" for q in (search_queries or [])[:5])
            negatives_count = len(excluded_keywords or [])
            targets_info = (
                f"📋 <b>Vaše zadání:</b>\n<i>{html.escape(user_query)}</i>\n\n"
                f"🔍 <b>Hledané dotazy:</b> {queries_str}\n"
                f"🛑 <b>Vylučovací slova:</b> {negatives_count} aktivních filtrů\n\n"
            )

        if active_start_hour is not None and active_end_hour is not None:
            schedule_info = f"⏰ <b>Aktivní okno:</b> {active_start_hour:02d}:00 – {active_end_hour:02d}:00 (šetření tokenů)\n"
        else:
            schedule_info = "⏰ <b>Režim:</b> Běží 24/7 s automatickým plánovačem.\n"

        msg = (
            "🚀 <b>Bazoš Scraper & AI Evaluator spuštěn!</b>\n\n"
            f"{targets_info}"
            f"{schedule_info}\n"
            "Při nalezení inzerátu s hodnocením <b>8/10 a vyšším</b> obdržíte okamžité upozornění."
        )
        return self.send_message(msg)

    def send_test_message(self) -> bool:
        """Odešle testovací zprávu na Telegram pro ověření funkčnosti."""
        msg = (
            "🔔 <b>Bazoš Scraper & AI Evaluator</b>\n\n"
            "Testovací notifikace z webového rozhraní proběhla úspěšně! Spojení s Telegram botem funguje bezchybně."
        )
        return self.send_message(msg)

    def send_top_deals(self, top_deals: List[Dict[str, Any]]) -> bool:
        """Odešle souhrnný report TOP 3 nejlepších nabídek za poslední měsíc."""
        if not top_deals:
            return self.send_message("ℹ️ V databázi nebyly nalezeny žádné TOP nabídky za poslední měsíc.")

        medals = ["🥇", "🥈", "🥉"]
        items_parts = []
        for i, deal in enumerate(top_deals[:3]):
            medal = medals[i] if i < len(medals) else f"#{i+1}"
            title = html.escape(str(deal.get("title", "Bez názvu")))
            price = deal.get("price")
            price_str = f"{price:,} Kč".replace(",", " ") if isinstance(price, int) else html.escape(str(deal.get("price_str") or "Neuvedena"))
            score = deal.get("score", 0)
            stars = "⭐️" * max(1, min(5, (score // 2) + (1 if score % 2 else 0)))
            url = deal.get("url") or f"https://www.bazos.cz/inzerat/{deal.get('id')}/"
            seen_at_str = str(deal.get("seen_at", ""))[:10]
            summary = html.escape(str(deal.get("summary", "")))
            summary_part = f"\n   💡 <i>{summary}</i>" if summary else ""

            items_parts.append(
                f"{medal} <b><a href=\"{url}\">{title}</a></b>\n"
                f"   💰 Cena: <b>{price_str}</b> | Skóre: <b>{score}/10</b> {stars} ({seen_at_str})"
                f"{summary_part}"
            )

        text = (
            "🏆 <b>TOP 3 NEJLEPŠÍ NABÍDKY ZA POSLEDNÍ MĚSÍC</b>\n\n"
            + "\n\n".join(items_parts)
            + "\n\n🤖 <i>Vygenerováno z lokálního webového rozhraní Bazoš Scraper AI</i>"
        )
        return self.send_message(text)
