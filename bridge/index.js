import express from "express";
import makeWASocket, { useMultiFileAuthState, DisconnectReason, fetchLatestBaileysVersion, downloadMediaMessage } from "@whiskeysockets/baileys";
import QRCode from "qrcode-terminal";
import pino from "pino";
import axios from "axios";
import fs from "fs";
import path from "path";
import 'dotenv/config';

// Suppress noisy libsignal session errors (e.g. "Bad MAC", "Failed to decrypt message with any known session")
// These are internal Signal protocol session-recovery messages, not fatal errors — Baileys handles them automatically.
// Intercepting at the stream level since these are written directly, bypassing console.error/warn.
const SIGNAL_NOISE_PATTERNS = [
    'Failed to decrypt message with any known session',
    'Bad MAC',
    'Session error',
    'Closing open session in favor of incoming prekey bundle',
    'Closing session',
    'SessionEntry',
    'libsignal'
];

const originalStdoutWrite = process.stdout.write.bind(process.stdout);
const originalStderrWrite = process.stderr.write.bind(process.stderr);

let suppressing = false;

const STICKERS_DIR = path.join(process.cwd(), "stickers");
if (!fs.existsSync(STICKERS_DIR)) fs.mkdirSync(STICKERS_DIR);

// Set CAPTURE_STICKERS=true in .env temporarily while you forward favorites to yourself
const CAPTURE_MODE = process.env.CAPTURE_STICKERS === "true";

async function captureSticker(msg) {
    try {
        const buffer = await downloadMediaMessage(
            msg,
            "buffer",
            {},
            { logger: pino({ level: "silent" }), reuploadRequest: sock.updateMediaMessage }
        );
        const filename = `sticker_${Date.now()}.webp`;
        fs.writeFileSync(path.join(STICKERS_DIR, filename), buffer);
        log(`Captured sticker → ${filename}`);
    } catch (err) {
        log("Failed to capture sticker:", err.message || err);
    }
}


function shouldSuppressLine(line) {
    if (SIGNAL_NOISE_PATTERNS.some(p => line.includes(p))) {
        suppressing = true;
        return true;
    }
    if (suppressing) {
        // Any indented line, or a line that's just a closing brace/bracket, is treated
        // as a continuation of the suppressed object/stack dump.
        if (/^\s/.test(line) || /^[)}\],]/.test(line.trim()) || line.trim() === '') {
            return true;
        }
        suppressing = false; // a genuinely new, non-indented line — stop suppressing
    }
    return false;
}

function filteredWrite(originalWrite) {
    return function (chunk, encoding, callback) {
        const str = chunk.toString();
        const lines = str.split('\n');
        const keptLines = lines.filter(line => !shouldSuppressLine(line));
        if (keptLines.length === 0 || keptLines.every(l => l === '')) {
            if (typeof encoding === 'function') encoding();
            else if (typeof callback === 'function') callback();
            return true;
        }
        return originalWrite(keptLines.join('\n'), encoding, callback);
    };
}

process.stdout.write = filteredWrite(originalStdoutWrite);
process.stderr.write = filteredWrite(originalStderrWrite);

const app = express();
app.use(express.json());
app.use(express.urlencoded({ extended: true }));

app.use((req, res, next) => {
  if (req.path.endsWith("/") && req.path.length > 1) {
    const query = req.url.slice(req.path.length);
    return res.redirect(301, req.path.slice(0, -1) + query);
  }
  next();
});

let sock;
let ready = false;
let messageQueue = [];

function log(...args) {
    console.log(new Date().toISOString(), ...args);
}

// Extracts text from various message types
function extractText(message) {
    return message?.conversation
        || message?.extendedTextMessage?.text
        || message?.imageMessage?.caption
        || message?.videoMessage?.caption
        || null;
}

// Individual chats only — excludes groups (@g.us), broadcast, and status updates.
// Accepts both @s.whatsapp.net (standard) and @lid (newer linked-device JID format)
function isIndividualChat(remoteJid) {
    return remoteJid?.endsWith('@s.whatsapp.net') || remoteJid?.endsWith('@lid');
}

// quotedMsg (optional): pass the original incoming message object to make this
// reply appear as a quoted/reply-to bubble in WhatsApp, like swipe-to-reply.
async function sendMessage(jid, message, quotedMsg = null) {
    if (!ready) {
        log("Bot not ready, queueing message for", jid);
        messageQueue.push({ jid, message, quotedMsg });
        return { queued: true, jid };
    }
    try {
        const options = quotedMsg ? { quoted: quotedMsg } : {};
        const sent = await sock.sendMessage(jid, { text: message }, options);
        log(`Message sent to ${jid}`, `${sent.key?.id || ''}`);
        log(`Message content: ${message}\n`);
        return { queued: false, jid, sent };
    } catch (err) {
        log("Failed to send message to", jid, err.message || err);
        return { queued: false, jid, error: err.message || err };
    }
}


async function sendSticker(jid, buffer, quotedMsg = null) {
    if (!ready) {
        log("Bot not ready, queueing sticker for", jid);
        messageQueue.push({ jid, sticker: buffer, quotedMsg });
        return { queued: true, jid };
    }
    try {
        const options = quotedMsg ? { quoted: quotedMsg } : {};
        const sent = await sock.sendMessage(jid, { sticker: buffer }, options);
        log(`Sticker sent to ${jid}`, `${sent.key?.id || ''}`);
        return { queued: false, jid, sent };
    } catch (err) {
        log("Failed to send sticker to", jid, err.message || err);
        return { queued: false, jid, error: err.message || err };
    }
}


function getRandomStickerBuffer() {
    const files = fs.readdirSync(STICKERS_DIR).filter(f => f.endsWith(".webp"));
    if (files.length === 0) return null;
    const pick = files[Math.floor(Math.random() * files.length)];
    log(`Sticker pool: ${files.length} files, picked ${pick}`);
    return fs.readFileSync(path.join(STICKERS_DIR, pick));
}

async function handleIncomingSticker(msg) {
    const remoteJid = msg.key.remoteJid;
    const buffer = getRandomStickerBuffer();

    if (!buffer) {
        log("No stickers found in", STICKERS_DIR, "— skipping sticker reply");
        return;
    }

    const delayMs = getRandomDelayMs();
    log(`Sticker from ${remoteJid} — sending one of yours back in ${(delayMs / 1000).toFixed(1)}s`);

    setTimeout(() => {
        sendSticker(remoteJid, buffer, msg);
    }, delayMs);
}

const FALLBACK_REPLY = process.env.FALLBACK_REPLY || "Thanks for your message! I'll get back to you shortly.";

// Forward incoming message to webhook, then reply with returned text after a delay.
// Falls back to a static test message if webhook is unset or fails, so the reply flow can still be tested.
// The reply is sent quoting the original incoming message.
async function handleIncomingMessage(msg) {
    const remoteJid = msg.key.remoteJid;

    if (!isIndividualChat(remoteJid)) {
        // log(`Skipped (not individual chat): ${remoteJid}`);
        return;
    }
    if (msg.key.fromMe) {
        // log(`Skipped (fromMe): ${remoteJid}`);
        return;
    }
    if (msg.message?.stickerMessage) {
        await handleIncomingSticker(msg);
        return;
    }

    const text = extractText(msg.message);
    if (!text) {
        log(`Skipped (no extractable text): ${remoteJid}, message keys: ${Object.keys(msg.message || {}).join(', ')}\n`);
        return;
    }

    log(`Incoming from ${remoteJid} (${msg.pushName || "unknown name"}): ${text}`);

    let replyText;

    if (!process.env.WEBHOOK_URL) {
        replyText = FALLBACK_REPLY;
    } else {
        try {
            const webhookRes = await axios.post(process.env.WEBHOOK_URL, {
                jid: remoteJid,
                message: text
            }, {
                headers: { 'x-api-key': process.env.WA_API_KEY },
                timeout: 90000
            });

            // null/undefined reply = new contact, no history yet — skip sending
            if (webhookRes.data?.reply === null || webhookRes.data?.reply === undefined) {
                log(`No reply generated for ${remoteJid} (new contact, no history yet) — skipping send\n`);
                return;
            }

            replyText = webhookRes.data.reply;
        } catch (err) {
            if (err.code === 'ECONNABORTED') {
                log(`⏱ Webhook timed out for ${remoteJid} — using fallback static reply\n`);
            } else {
                log("Webhook call failed: ", err.message || err, "— using fallback static reply");
            }
            replyText = FALLBACK_REPLY;
        }
    }

    const delayMs = getRandomDelayMs();
    log(`Replying to ${remoteJid} in ${(delayMs / 1000).toFixed(1)}s`);

    try {
        await sock.sendPresenceUpdate('composing', remoteJid);
    } catch (e) {
        // non-critical, don't block reply on presence failure
    }

    setTimeout(async () => {
        try {
            await sock.sendPresenceUpdate('paused', remoteJid);
        } catch (e) {
            // non-critical
        }
        sendMessage(remoteJid, replyText, msg); // quote the original message
    }, delayMs);
}

async function startWhatsApp() {
    try {
        log("Starting WhatsApp connection...");
        const { state, saveCreds } = await useMultiFileAuthState("auth");
        const { version } = await fetchLatestBaileysVersion();
        log("Using Baileys version:", version.join('.'));

        sock = makeWASocket({
            auth: state,
            version,
            logger: pino({ level: "silent" })
        });

        sock.ev.on("connection.update", (update) => {
            const { connection, lastDisconnect, qr } = update;
            if (qr) QRCode.generate(qr, { small: true });

            if (connection === "open") {
                ready = true;
                log("🚀 WhatsApp connected!\n");
                while (messageQueue.length) {
                    const item = messageQueue.shift();
                    if (item.sticker) {
                        sendSticker(item.jid, item.sticker, item.quotedMsg);
                    } else {
                        sendMessage(item.jid, item.message, item.quotedMsg);
                    }
                }
            }

            if (connection === "close") {
                ready = false;
                const reason = lastDisconnect?.error?.output?.statusCode;
                log("Connection closed. Reason code:", reason);
                if (reason !== DisconnectReason.loggedOut) {
                    log("Reconnecting in 5s...");
                    setTimeout(startWhatsApp, 5000);
                } else {
                    log("Logged out. Scan QR again.");
                }
            }
        });

        sock.ev.on("creds.update", saveCreds);

        // Listen for new messages
        sock.ev.on("messages.upsert", async ({ messages, type }) => {
            try {
                // log(` messages.upsert fired — type: ${type}, count: ${messages.length}`);
                if (type !== "notify") {
                    // log(` Skipped batch (type is '${type}', not 'notify' — synced/non-notification message, not a new live message)`);
                    return;
                }
                for (const msg of messages) {
                    if (CAPTURE_MODE && msg.key.fromMe && msg.message?.stickerMessage) {
                        await captureSticker(msg);
                        continue;
                    }
                    // log(`   raw: remoteJid=${msg.key.remoteJid}, fromMe=${msg.key.fromMe}, id=${msg.key.id}`);
                    await handleIncomingMessage(msg);
                }
            } catch (err) {
                log("Error in messages.upsert handler:", err.message || err);
            }
        });

    } catch (err) {
        log("Error starting WhatsApp:", err);
        setTimeout(startWhatsApp, 5000);
    }
}

app.get("/", (req, res) => {
    res.json({ status: "Success", message: "Whatsapp service is running" });
});

app.get("/health", (req, res) => {
    const apiKey = req.headers['x-api-key'];
    if (!apiKey || apiKey !== process.env.WA_API_KEY) {
        return res.status(401).json({ success: false, error: "Unauthorized" });
    }
    res.json({
        success: true,
        message: "API is active",
        whatsapp_ready: ready,
        queued_messages: messageQueue.length,
        last_disconnect: sock?.lastDisconnect || null
    });
});

app.post("/send-message", async (req, res) => {
    const apiKey = req.headers['x-api-key'];
    if (!apiKey || apiKey !== process.env.WA_API_KEY) {
        return res.status(401).json({ success: false, error: "Unauthorized" });
    }
    const { phone, message } = req.body;
    if (!phone || !message) return res.status(400).json({ success: false, error: "phone and message required" });
    const jid = phone + "@s.whatsapp.net";
    try {
        const result = await sendMessage(jid, message);
        if (result.queued) {
            res.json({ success: true, message: "Bot not ready. Message queued." });
        } else if (result.error) {
            res.status(500).json({ success: false, message: "Failed to send message", error: result.error });
        } else {
            res.json({ success: true, message: "Message sent successfully." });
        }
    } catch (err) {
        res.status(500).json({ success: false, message: "Unexpected error", error: err.message });
        log("Unexpected error sending message:", err.message);
    }
});

function getRandomDelayMs(minSeconds = 3, maxSeconds = 9) {
    const min = parseInt(process.env.REPLY_DELAY_MIN || minSeconds, 10);
    const max = parseInt(process.env.REPLY_DELAY_MAX || maxSeconds, 10);
    const randomSeconds = Math.random() * (max - min) + min;
    return Math.round(randomSeconds * 1000);
}

startWhatsApp();

const PORT = process.env.PORT || 8080;
app.listen(PORT, () => log(`Server running on port ${PORT}`));