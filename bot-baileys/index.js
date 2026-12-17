const fs = require('fs');
const path = require('path');
const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    downloadMediaMessage,
    fetchLatestBaileysVersion,
    fetchLatestWaWebVersion
} = require('@whiskeysockets/baileys');
const qrcode = require('qrcode-terminal');
const pino = require('pino');

// Baca .env dari folder proyek induk (atau folder saat ini) tanpa perlu dependensi tambahan
function muatEnvLokal() {
    const kandidat = [
        path.resolve(__dirname, '..', '.env'),
        path.resolve(__dirname, '.env')
    ];
    for (const fileEnv of kandidat) {
        if (!fs.existsSync(fileEnv)) continue;
        const isi = fs.readFileSync(fileEnv, 'utf8');
        for (const barisMentah of isi.split(/\r?\n/)) {
            const baris = barisMentah.trim();
            if (!baris || baris.startsWith('#')) continue;
            const eq = baris.indexOf('=');
            if (eq === -1) continue;
            const kunci = baris.slice(0, eq).trim();
            let nilai = baris.slice(eq + 1).trim();
            if ((nilai.startsWith('"') && nilai.endsWith('"')) ||
                (nilai.startsWith("'") && nilai.endsWith("'"))) {
                nilai = nilai.slice(1, -1);
            }
            if (!(kunci in process.env)) {
                process.env[kunci] = nilai;
            }
        }
    }
}

muatEnvLokal();

const API_URL = (process.env.API_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
const INTERVAL_PENGINGAT_MS = Math.max(15, parseInt(process.env.INTERVAL_PENGINGAT_DETIK || '60', 10) || 60) * 1000;
const MODE_TERBUKA = ['1', 'true', 'yes', 'on'].includes((process.env.MODE_TERBUKA || '').trim().toLowerCase());
const ASK_AKTIF = !['0', 'false', 'no', 'off'].includes((process.env.ASK_AKTIF || 'true').trim().toLowerCase());
const ASK_SYNC_HISTORY = !['0', 'false', 'no', 'off'].includes((process.env.ASK_SYNC_HISTORY || 'true').trim().toLowerCase());
const ASK_TIMEOUT_DETIK = Math.max(15, Math.min(180, parseInt(process.env.ASK_TIMEOUT_DETIK || '75', 10) || 75));
const ASK_TIMEOUT_MS = (ASK_TIMEOUT_DETIK + 20) * 1000;
const MAKS_MEDIA_BYTE = 10 * 1024 * 1024; // 10 MB
const MAKS_MEDIA_ASK_BYTE = 25 * 1024 * 1024; // 25 MB untuk lampiran inbox /ask (termasuk Export Chat WA .txt)

function normalisasiNomor(teks) {
    if (!teks) return '';
    const sebelumAt = teks.split('@')[0].split(':')[0];
    let digit = sebelumAt.replace(/\D/g, '');
    if (digit.startsWith('0')) {
        digit = '62' + digit.slice(1);
    }
    return digit;
}

function muatWhitelist() {
    const nomorSet = new Set();
    const jidLangsungSet = new Set();
    const grupSet = new Set();
    let nomorUtama = '';

    const rawNomor = (process.env.NOMOR_KAMU || '').split(',').map((s) => s.trim()).filter(Boolean);
    for (const entri of rawNomor) {
        if (entri.endsWith('@g.us')) {
            grupSet.add(entri);
        } else if (entri.endsWith('@lid')) {
            jidLangsungSet.add(entri);
        } else {
            const norm = normalisasiNomor(entri);
            if (norm) {
                nomorSet.add(norm);
                if (!nomorUtama) nomorUtama = norm;
            }
        }
    }

    const rawGrup = (process.env.WHITELIST_GRUP || '').split(',').map((s) => s.trim()).filter(Boolean);
    for (const g of rawGrup) {
        grupSet.add(g.includes('@') ? g : `${g}@g.us`);
    }

    return { nomorSet, jidLangsungSet, grupSet, nomorUtama };
}

const WHITELIST = muatWhitelist();
let jidTujuanPengingat = WHITELIST.nomorUtama ? `${WHITELIST.nomorUtama}@s.whatsapp.net` : '';
let jidChatOwnerTerakhir = jidTujuanPengingat;
let timerPengingat = null;
let timerAwalPengingat = null;
let timerReconnect = null;
let sedangCekPengingat = false;
let percobaanReconnect = 0;
let sudahLogWhitelist = false;
let versiWACache = null;
let waktuAmbilVersiWA = 0;
const CACHE_VERSI_WA_MS = 6 * 60 * 60 * 1000; // 6 jam
const JEDA_RECONNECT_MS = [3000, 6000, 12000, 20000];
const cacheMetadataGrup = new Map();
const CACHE_METADATA_GRUP_MS = 15 * 60 * 1000;
const CACHE_METADATA_GRUP_MAX = 200;
const sedangAskPerChat = new Map();
const MAKS_ASK_SERENTAK_CHAT = 2;
const sesiGameGrupAktif = new Set();
let timerGamePoll = null;
let sedangPollGame = false;

function apakahOwner(msg, whitelist = WHITELIST) {
    const remoteJid = msg?.key?.remoteJid || '';
    if (!remoteJid || remoteJid === 'status@broadcast') return false;
    if (whitelist.nomorSet.size === 0 && whitelist.jidLangsungSet.size === 0) return false;
    const kandidat = remoteJid.endsWith('@g.us')
        ? [msg.key.participant, msg.key.participantAlt].filter(Boolean)
        : [remoteJid, msg.key.remoteJidAlt].filter(Boolean);
    return kandidat.some((jid) =>
        whitelist.jidLangsungSet.has(jid) || whitelist.nomorSet.has(normalisasiNomor(jid))
    );
}

function apakahDiizinkan(msg) {
    const remoteJid = msg.key?.remoteJid || '';
    if (!remoteJid || remoteJid === 'status@broadcast') return false;

    const adaWhitelist = WHITELIST.nomorSet.size > 0 || WHITELIST.jidLangsungSet.size > 0 || WHITELIST.grupSet.size > 0;
    if (!adaWhitelist) {
        if (MODE_TERBUKA) return true;
        console.warn('[Keamanan] NOMOR_KAMU belum diatur di .env. Pesan diabaikan demi keamanan.');
        return false;
    }

    // Pesan grup: harus masuk WHITELIST_GRUP
    if (remoteJid.endsWith('@g.us')) {
        if (!WHITELIST.grupSet.has(remoteJid)) return false;
        if (WHITELIST.nomorSet.size === 0 && WHITELIST.jidLangsungSet.size === 0) return true;
        const kandidatPengirim = [msg.key.participant, msg.key.participantAlt].filter(Boolean);
        return kandidatPengirim.some((jid) =>
            WHITELIST.jidLangsungSet.has(jid) || WHITELIST.nomorSet.has(normalisasiNomor(jid))
        );
    }

    // Pesan pribadi (mendukung JID @s.whatsapp.net maupun @lid Baileys v7 via remoteJidAlt)
    const kandidat = [remoteJid, msg.key.remoteJidAlt].filter(Boolean);
    return kandidat.some((jid) =>
        WHITELIST.jidLangsungSet.has(jid) || WHITELIST.nomorSet.has(normalisasiNomor(jid))
    );
}

function bukaIsiPesan(message) {
    let isi = message;
    for (let i = 0; i < 4 && isi; i++) {
        if (isi.ephemeralMessage?.message) {
            isi = isi.ephemeralMessage.message;
        } else if (isi.viewOnceMessage?.message) {
            isi = isi.viewOnceMessage.message;
        } else if (isi.viewOnceMessageV2?.message) {
            isi = isi.viewOnceMessageV2.message;
        } else if (isi.viewOnceMessageV2Extension?.message) {
            isi = isi.viewOnceMessageV2Extension.message;
        } else if (isi.documentWithCaptionMessage?.message) {
            isi = isi.documentWithCaptionMessage.message;
        } else {
            break;
        }
    }
    return isi;
}

const pesanBotTerkirim = new Set();
const MAKS_JEJAK_PESAN_BOT = 500;
const pesanDiproses = new Set();
const MAKS_JEJAK_PESAN_DIPROSES = 500;

function sudahDiprosesPesan(msgId, jejak = pesanDiproses) {
    if (!msgId) return false;
    if (jejak.has(msgId)) return true;
    if (jejak.size >= MAKS_JEJAK_PESAN_DIPROSES) {
        const terlama = jejak.values().next().value;
        if (terlama !== undefined) jejak.delete(terlama);
    }
    jejak.add(msgId);
    return false;
}

function catatPesanBotTerkirim(sentMsg) {
    const id = sentMsg?.key?.id;
    if (!id) return;
    if (!pesanBotTerkirim.has(id) && pesanBotTerkirim.size >= MAKS_JEJAK_PESAN_BOT) {
        const terlama = pesanBotTerkirim.values().next().value;
        if (terlama !== undefined) pesanBotTerkirim.delete(terlama);
    }
    pesanBotTerkirim.add(id);
}

function identitasBot(sock) {
    const idRaw = sock?.user?.id || '';
    const lidRaw = sock?.user?.lid || '';
    const phoneDigits = normalisasiNomor(idRaw);
    const lidBase = lidRaw ? lidRaw.split('@')[0].split(':')[0] : '';
    return { idRaw, lidRaw, phoneDigits, lidBase };
}

function apakahTagBot(sock, contextInfo) {
    const mentioned = Array.isArray(contextInfo?.mentionedJid) ? contextInfo.mentionedJid : [];
    if (!mentioned.length) return false;
    const bot = identitasBot(sock);
    for (const jid of mentioned) {
        if (!jid) continue;
        const base = jid.split('@')[0].split(':')[0];
        if (bot.phoneDigits && normalisasiNomor(jid) === bot.phoneDigits) return true;
        if (bot.lidBase && base === bot.lidBase) return true;
    }
    return false;
}

function apakahReplyKeBot(sock, contextInfo, jejakBot = pesanBotTerkirim) {
    if (!contextInfo?.quotedMessage) return false;
    if (contextInfo.stanzaId && jejakBot && jejakBot.has(contextInfo.stanzaId)) {
        return true;
    }
    const participant = contextInfo.participant || '';
    if (!participant) return false;
    const bot = identitasBot(sock);
    const base = participant.split('@')[0].split(':')[0];
    if (bot.phoneDigits && normalisasiNomor(participant) === bot.phoneDigits) return true;
    if (bot.lidBase && base === bot.lidBase) return true;
    return false;
}

function deteksiBalasanKontekstual(teks, quotedText, isOwner, replyKeBot) {
    if (!isOwner || !quotedText) return null;
    const low = String(teks || '').trim().toLowerCase().replace(/\s+/g, ' ');
    if (!low) return null;

    // 1. Reply DM persetujuan outbox ("ok"/"gas" atau "tolak") tanpa perlu ketik "/setuju A12"
    const mApp = quotedText.match(/\/setuju\s+(A\d+)\b/i) || quotedText.match(/Outbox[^(]*\((A\d+)\)/i);
    if (mApp) {
        const code = mApp[1].toUpperCase();
        if (/^(?:ok|oke|ya|gas|acc|setuju|approve|lanjut)$/.test(low)) {
            return { tipe: 'approve', code, setuju: true };
        }
        if (/^(?:tolak|tidak|no|batal|ga|gak|nggak|reject)$/.test(low)) {
            return { tipe: 'approve', code, setuju: false };
        }
    }

    // 2. Reply notifikasi transaksi Gmail Bank (#g12) untuk koreksi kategori / undo langsung
    const mBank = quotedText.match(/#(g\d+)\b/i);
    if (mBank) {
        const ref = '#' + mBank[1].toLowerCase();
        if (/^(?:undo|batal|hapus)$/.test(low)) {
            return { tipe: 'proses', teks: '/undo' };
        }
        const mKat = low.match(/^(?:(?:ganti|ubah|pindah|koreksi)(?:\s+ke)?\s+)?(jajan|makan|alat|mingguan|bulanan|rutin|transport|hiburan)$/);
        if (mKat) {
            const petaKat = { makan: 'jajan', rutin: 'bulanan', transport: 'bulanan' };
            const kat = petaKat[mKat[1]] || mKat[1];
            return { tipe: 'proses', teks: `/koreksi ${ref} ${kat}` };
        }
    }

    // 3. Reply pesan jawaban AI bot dengan "hapus"/"del" (tanpa perlu ketik "/clear")
    if (replyKeBot && /^(?:hapus|del|delete)$/.test(low)) {
        return { tipe: 'clear_quoted' };
    }

    return null;
}

function apakahCaptionUntukAsk(caption) {
    const teks = String(caption || '').trim();
    if (!teks) return false;
    if (/^(\/ask\b|!)/i.test(teks)) return true;
    const low = teks.toLowerCase();
    // Jika jelas terkait struk/belanja tanpa tanda tanya -> tetap masuk scan struk
    if (!teks.includes('?') && /\b(struk|nota|bon|kwitansi|kuitansi|qris|tunai|belanja|catat|bayar)\b/.test(low)) {
        return false;
    }
    if (teks.includes('?') || teks.length > 35) return true;
    return /\b(jelaskan|jelasin|apa\s+ini|apa\s+itu|translate|terjemah|ringkas|baca|koreksi|cek|kode|code|error|tolong|bantu|jawab|hitung|cari|fairy|analisis)\b/.test(low);
}

function bersihkanPemicuAsk(teks, sockOrBot) {
    let hasil = (teks || '').trim();
    const bot = sockOrBot?.user ? identitasBot(sockOrBot) : (sockOrBot || {});
    if (bot.phoneDigits) {
        hasil = hasil.replace(new RegExp(`^@${bot.phoneDigits}\\b[:\\s,-]*`, 'i'), '').trim();
    }
    if (bot.lidBase) {
        hasil = hasil.replace(new RegExp(`^@${bot.lidBase}\\b[:\\s,-]*`, 'i'), '').trim();
    }
    if (/^\/ask(?:@\S+)?(?:\s|$)/i.test(hasil)) {
        hasil = hasil.replace(/^\/ask(?:@\S+)?\s*/i, '').trim();
    }
    return hasil;
}

function klasifikasiPerintahSlash(teks) {
    const bersih = String(teks || '').trim();
    if (!bersih.startsWith('/')) return null;
    if (/^\/(?:bantuan|help|menu)(?:@\S+)?$/i.test(bersih)) return 'bantuan';
    if (/^\/(?:game|stopgame)(?:@\S+)?(?:\s|$)/i.test(bersih)) return 'game_local';
    if (/^\/ask\s+(on|off)(?:\s+(all|semua))?$/i.test(bersih)) return 'admin_ask';
    if (/^\/clear(?:\s+(\d+))?$/i.test(bersih)) return 'admin_ask';
    if (/^\/persona(?:\s+([\s\S]+))?$/i.test(bersih)) return 'admin_ask';
    if (/^\/(setuju|tolak)\s+(\S+)/i.test(bersih)) return 'admin_ask';
    if (/^\/ask(?:@\S+)?(?:\s|$)/i.test(bersih)) return null;
    return 'owner_slash';
}

function ambilTeksDariIsi(isiPesan) {
    if (!isiPesan || typeof isiPesan !== 'object') return '';
    const dasar =
        isiPesan.conversation ||
        isiPesan.extendedTextMessage?.text ||
        isiPesan.imageMessage?.caption ||
        isiPesan.documentMessage?.caption ||
        isiPesan.videoMessage?.caption ||
        '';
    if (dasar && String(dasar).trim()) {
        return String(dasar).trim();
    }

    // Format khusus yang sering dipakai bot game WhatsApp (buttons, template, list, interactive)
    const bagian = [];
    if (isiPesan.buttonsMessage) {
        bagian.push(isiPesan.buttonsMessage.contentText, isiPesan.buttonsMessage.footerText);
    } else if (isiPesan.templateMessage) {
        const tpl =
            isiPesan.templateMessage.hydratedTemplate ||
            isiPesan.templateMessage.hydratedFourRowTemplate ||
            {};
        bagian.push(tpl.hydratedTitleText, tpl.hydratedContentText, tpl.hydratedFooterText);
    } else if (isiPesan.listMessage) {
        bagian.push(isiPesan.listMessage.title, isiPesan.listMessage.description, isiPesan.listMessage.footerText);
    } else if (isiPesan.interactiveMessage) {
        bagian.push(
            isiPesan.interactiveMessage.header?.title,
            isiPesan.interactiveMessage.body?.text,
            isiPesan.interactiveMessage.footer?.text
        );
    } else if (isiPesan.buttonsResponseMessage) {
        bagian.push(isiPesan.buttonsResponseMessage.selectedDisplayText);
    } else if (isiPesan.listResponseMessage) {
        bagian.push(isiPesan.listResponseMessage.title, isiPesan.listResponseMessage.description);
    } else if (isiPesan.templateButtonReplyMessage) {
        bagian.push(isiPesan.templateButtonReplyMessage.selectedDisplayText);
    }
    return bagian.filter((x) => typeof x === 'string' && x.trim()).map((x) => x.trim()).join('\n').trim();
}

function konversiTimestampKeWibIso(tsRaw) {
    if (tsRaw === undefined || tsRaw === null) return '';
    let sec = 0;
    if (typeof tsRaw === 'number') {
        sec = tsRaw;
    } else if (typeof tsRaw === 'bigint') {
        sec = Number(tsRaw);
    } else if (typeof tsRaw === 'string') {
        sec = parseInt(tsRaw, 10) || 0;
    } else if (typeof tsRaw === 'object') {
        if (typeof tsRaw.toNumber === 'function') {
            sec = tsRaw.toNumber();
        } else if (typeof tsRaw.low === 'number') {
            sec = tsRaw.low;
        }
    }
    if (!Number.isFinite(sec) || sec <= 0) return '';
    if (sec > 1e12) sec = Math.floor(sec / 1000);
    const d = new Date((sec + 7 * 3600) * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const pad = (n) => String(n).padStart(2, '0');
    return (
        `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}` +
        `T${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}+07:00`
    );
}

function ambilTeksDariQuoted(quotedMessage) {
    const inner = bukaIsiPesan(quotedMessage);
    if (!inner) return '';
    return ambilTeksDariIsi(inner);
}

function ambilInfoPesan(isiPesan) {
    const teks = ambilTeksDariIsi(isiPesan);
    const contextInfo =
        isiPesan?.extendedTextMessage?.contextInfo ||
        isiPesan?.imageMessage?.contextInfo ||
        isiPesan?.documentMessage?.contextInfo ||
        isiPesan?.audioMessage?.contextInfo ||
        isiPesan?.videoMessage?.contextInfo ||
        isiPesan?.buttonsMessage?.contextInfo ||
        isiPesan?.templateMessage?.contextInfo ||
        isiPesan?.listMessage?.contextInfo ||
        isiPesan?.interactiveMessage?.contextInfo ||
        isiPesan?.buttonsResponseMessage?.contextInfo ||
        isiPesan?.listResponseMessage?.contextInfo ||
        null;
    const quotedText = ambilTeksDariQuoted(contextInfo?.quotedMessage);
    return { teks, contextInfo, quotedText };
}

function escapeRegExp(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function siapkanMentionTeks(teks, pesertaList) {
    if (!teks || !teks.includes('@') || !Array.isArray(pesertaList) || !pesertaList.length) {
        return { text: teks || '', mentions: [] };
    }

    // Pemetaan nama (lowercase) -> Set kandidat JID agar nama ambigu tidak salah mention
    const petaNama = new Map();
    for (const p of pesertaList) {
        const jid = p?.jid || '';
        if (!jid) continue;
        const namaKandidat = new Set();
        for (const sumber of [p.display_name, p.push_name]) {
            const bersih = String(sumber || '').trim();
            if (!bersih) continue;
            namaKandidat.add(bersih);
            const kataPertama = bersih.split(/\s+/)[0];
            if (kataPertama.length >= 3) namaKandidat.add(kataPertama);
        }
        for (const nm of namaKandidat) {
            const k = nm.toLowerCase();
            if (!petaNama.has(k)) petaNama.set(k, new Map());
            petaNama.get(k).set(jid, nm);
        }
    }

    const unik = [];
    for (const [keyLower, jidMap] of petaNama.entries()) {
        if (jidMap.size === 1) {
            const [[jid, namaAsli]] = jidMap.entries();
            unik.push({ keyLower, jid, namaAsli });
        }
    }
    unik.sort((a, b) => b.namaAsli.length - a.namaAsli.length);
    if (!unik.length) return { text: teks, mentions: [] };

    const mentionsSet = new Set();
    const segmen = teks.split(/(```[\s\S]*?```)/g);
    for (let i = 0; i < segmen.length; i += 2) {
        let bagian = segmen[i];
        for (const item of unik) {
            const localToken = item.jid.split('@')[0].split(':')[0];
            if (!localToken) continue;
            const re = new RegExp(`(^|[\\s(\\[{\"'*])@${escapeRegExp(item.namaAsli)}(?=$|[\\s,.:;!?\\])}\"'*])`, 'gi');
            bagian = bagian.replace(re, (full, prefix) => {
                mentionsSet.add(item.jid);
                return `${prefix}@${localToken}`;
            });
        }
        segmen[i] = bagian;
    }
    return { text: segmen.join(''), mentions: Array.from(mentionsSet) };
}

async function ambilPesertaGrup(sock, groupJid) {
    if (!groupJid || !groupJid.endsWith('@g.us')) return [];
    const cached = cacheMetadataGrup.get(groupJid);
    if (cached && (Date.now() - cached.waktu) < CACHE_METADATA_GRUP_MS) {
        return cached.peserta;
    }
    try {
        const meta = await sock.groupMetadata(groupJid);
        const peserta = (meta?.participants || []).map((p) => ({
            jid: p.id,
            phone: normalisasiNomor(p.phoneNumber || (String(p.id).endsWith('@s.whatsapp.net') ? p.id : '')),
            display_name: p.notify || p.name || '',
            push_name: ''
        }));
        const subject = String(meta?.subject || '').trim();
        if (!cacheMetadataGrup.has(groupJid) && cacheMetadataGrup.size >= CACHE_METADATA_GRUP_MAX) {
            const kunciTerlama = cacheMetadataGrup.keys().next().value;
            if (kunciTerlama !== undefined) cacheMetadataGrup.delete(kunciTerlama);
        }
        cacheMetadataGrup.set(groupJid, { waktu: Date.now(), peserta, subject });
        return peserta;
    } catch (err) {
        console.warn('[Ask] Gagal memuat metadata grup:', err.message);
        return cached ? cached.peserta : [];
    }
}

function ambilNamaGrupCache(sock, groupJid) {
    if (!groupJid || !groupJid.endsWith('@g.us')) return '';
    const cached = cacheMetadataGrup.get(groupJid);
    if (cached && (Date.now() - cached.waktu) < CACHE_METADATA_GRUP_MS) {
        return cached.subject || '';
    }
    // Muat metadata grup secara malas di latar belakang tanpa memblokir socket
    if (sock && typeof sock.groupMetadata === 'function') {
        ambilPesertaGrup(sock, groupJid).catch(() => {});
    }
    return cached?.subject || '';
}

async function fetchDenganTimeout(url, opsi = {}, timeoutMs = 30000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
        return await fetch(url, { ...opsi, signal: controller.signal });
    } finally {
        clearTimeout(timer);
    }
}

async function postApiJson(pathEndpoint, body, timeoutMs = 30000) {
    const resp = await fetchDenganTimeout(`${API_URL}${pathEndpoint}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
    }, timeoutMs);
    if (!resp.ok) {
        throw new Error(`HTTP ${resp.status} pada ${pathEndpoint}`);
    }
    return resp.json();
}

async function kirimBalasan(sock, tujuan, data) {
    if (!data) return;
    if (data.gambar_base64) {
        const buffer = Buffer.from(data.gambar_base64, 'base64');
        const sentImg = await sock.sendMessage(tujuan, {
            image: buffer,
            caption: data.caption || data.balasan || ''
        });
        catatPesanBotTerkirim(sentImg);
        return;
    }
    if (data.balasan) {
        const sentTxt = await sock.sendMessage(tujuan, { text: data.balasan });
        catatPesanBotTerkirim(sentTxt);
    }
}

async function kirimBalasanAsk(sock, chatId, hasil, quotedMsg, promptMsgId, isGroup) {
    let peserta = Array.isArray(hasil?.participants) ? hasil.participants : [];
    if (isGroup && !peserta.length) {
        peserta = await ambilPesertaGrup(sock, chatId);
    }

    const opsiQuoted = quotedMsg ? { quoted: quotedMsg } : {};
    const teksMentah = hasil?.teks || '';
    if (teksMentah) {
        const { text, mentions } = isGroup ? siapkanMentionTeks(teksMentah, peserta) : { text: teksMentah, mentions: [] };
        const sent = await sock.sendMessage(
            chatId,
            mentions.length ? { text, mentions } : { text },
            opsiQuoted
        );
        catatPesanBotTerkirim(sent);
        if (sent?.key?.id) {
            postApiJson('/ask/track_ai', {
                chat_id: chatId,
                wa_msg_id: sent.key.id,
                wa_msg_key: sent.key,
                prompt_msg_id: promptMsgId || '',
                reply_text: teksMentah
            }, 10000).catch(() => {});
        }
    }

    const outboxFiles = Array.isArray(hasil?.outbox_files) ? hasil.outbox_files : [];
    for (const file of outboxFiles) {
        if (!file?.data_base64) continue;
        const buffer = Buffer.from(file.data_base64, 'base64');
        const mime = (file.mime_type || 'application/octet-stream').split(';')[0].trim();
        const capRaw = file.caption || '';
        const { text: capText, mentions } = isGroup && capRaw
            ? siapkanMentionTeks(capRaw, peserta)
            : { text: capRaw, mentions: [] };
        const payload = mime.startsWith('image/')
            ? { image: buffer, caption: capText, ...(mentions.length ? { mentions } : {}) }
            : { document: buffer, mimetype: mime, fileName: file.filename || 'output.pdf', caption: capText, ...(mentions.length ? { mentions } : {}) };
        const sentFile = await sock.sendMessage(chatId, payload, opsiQuoted);
        catatPesanBotTerkirim(sentFile);
        if (sentFile?.key?.id) {
            postApiJson('/ask/track_ai', {
                chat_id: chatId,
                wa_msg_id: sentFile.key.id,
                wa_msg_key: sentFile.key,
                prompt_msg_id: promptMsgId || '',
                reply_text: `[File Outbox: ${file.filename}]`
            }, 10000).catch(() => {});
        }
    }
}

function hentikanPenjadwalPengingat() {
    if (timerAwalPengingat) {
        clearTimeout(timerAwalPengingat);
        timerAwalPengingat = null;
    }
    if (timerPengingat) {
        clearInterval(timerPengingat);
        timerPengingat = null;
    }
}

function mulaiPenjadwalPengingat(sock) {
    hentikanPenjadwalPengingat();
    if (!jidTujuanPengingat) {
        console.warn('⚠️ Pengingat proaktif nonaktif karena NOMOR_KAMU belum diisi di .env.');
        return;
    }

    const periksa = async () => {
        if (sedangCekPengingat || !jidTujuanPengingat) return;
        sedangCekPengingat = true;
        try {
            const response = await fetchDenganTimeout(`${API_URL}/pengingat`, {}, 25000);
            if (!response.ok) return;
            const data = await response.json();
            if (data.pesan) {
                console.log(`[Pengingat Proaktif -> ${jidTujuanPengingat}] Mengirim pengingat...`);
                const sentNotif = await sock.sendMessage(jidTujuanPengingat, { text: data.pesan });
                catatPesanBotTerkirim(sentNotif);
                if (ASK_AKTIF) {
                    const chatTargetMem = jidChatOwnerTerakhir || jidTujuanPengingat;
                    postApiJson('/ask/record', {
                        chat_id: chatTargetMem,
                        msg_id: sentNotif?.key?.id || `proaktif_${Date.now()}`,
                        sender_jid: 'assistant:proaktif',
                        sender_name: 'Notifikasi Bot',
                        phone: '',
                        text: data.pesan
                    }, 10000).catch(() => {});
                }
            }
        } catch (error) {
            console.error('[Pengingat] Gagal memeriksa pengingat:', error.message);
        } finally {
            sedangCekPengingat = false;
        }
    };

    console.log(`⏰ Penjadwal pengingat aktif tiap ${INTERVAL_PENGINGAT_MS / 1000} detik -> ${jidTujuanPengingat}`);
    timerAwalPengingat = setTimeout(periksa, 5000);
    timerPengingat = setInterval(periksa, INTERVAL_PENGINGAT_MS);
}

function hentikanLoopGame() {
    if (timerGamePoll) {
        clearInterval(timerGamePoll);
        timerGamePoll = null;
    }
}

async function kirimLaporanGameOwner(sock, teksLaporan) {
    const tujuan = jidChatOwnerTerakhir || jidTujuanPengingat;
    if (!sock || !tujuan || !teksLaporan) return;
    try {
        const sent = await sock.sendMessage(tujuan, { text: teksLaporan });
        catatPesanBotTerkirim(sent);
    } catch (err) {
        console.warn('[AutoGame DM]', err.message);
    }
}

function sinkronGrupGameAktif(sock, activeGroups, isActive) {
    if (Array.isArray(activeGroups)) {
        sesiGameGrupAktif.clear();
        for (const cid of activeGroups) {
            if (cid) sesiGameGrupAktif.add(cid);
        }
    }
    if (isActive || sesiGameGrupAktif.size > 0) {
        mulaiLoopGame(sock);
    } else {
        hentikanLoopGame();
    }
}

async function eksekusiPollGame(sock) {
    if (!sock || sock !== sockAktif || sedangPollGame || !ASK_AKTIF) return;
    sedangPollGame = true;
    try {
        const res = await postApiJson('/game/poll', {}, 15000);
        const actions = Array.isArray(res?.actions) ? res.actions : [];
        for (const act of actions) {
            if (!act?.chat_id || !act?.text) continue;
            try {
                const opsi = act.reply_msg_key ? { quoted: { key: act.reply_msg_key } } : {};
                const sent = await sock.sendMessage(act.chat_id, { text: act.text }, opsi);
                catatPesanBotTerkirim(sent);
                if (sent?.key?.id) {
                    postApiJson('/game/sent', { chat_id: act.chat_id, wa_msg_id: sent.key.id }, 8000).catch(() => {});
                }
                console.log(`🎮 [AutoGame -> ${act.chat_id}] ${act.text}`);
            } catch (errSend) {
                console.warn('[AutoGame Send]', errSend.message);
            }
        }
        const ownerDms = Array.isArray(res?.owner_dms) ? res.owner_dms : [];
        for (const dm of ownerDms) {
            await kirimLaporanGameOwner(sock, dm);
        }
        sinkronGrupGameAktif(sock, res?.active_groups, Boolean(res?.game_session_active));
    } catch (err) {
        console.warn('[AutoGame Poll]', err.message);
    } finally {
        sedangPollGame = false;
    }
}

function mulaiLoopGame(sock) {
    if (!sock || !ASK_AKTIF) return;
    if (timerGamePoll) return;
    timerGamePoll = setInterval(() => {
        eksekusiPollGame(sock).catch(() => {});
    }, 2000);
}

let utamakanWaWeb = false;

async function ambilVersiWA(paksaRefresh = false) {
    if (!paksaRefresh && versiWACache && (Date.now() - waktuAmbilVersiWA) < CACHE_VERSI_WA_MS) {
        return versiWACache;
    }

    const sumber = utamakanWaWeb
        ? ['waweb', 'baileys']
        : ['baileys', 'waweb'];

    let versi = null;
    for (const nama of sumber) {
        try {
            if (nama === 'baileys') {
                const res = await fetchLatestBaileysVersion();
                if (res?.isLatest && Array.isArray(res.version)) {
                    versi = res.version;
                    break;
                }
            } else {
                const wa = await fetchLatestWaWebVersion({});
                if (Array.isArray(wa?.version)) {
                    versi = wa.version;
                    break;
                }
            }
        } catch (error) {
            console.warn(`[Baileys] Gagal mengambil versi (${nama}):`, error.message);
        }
    }

    if (versi) {
        versiWACache = versi;
        waktuAmbilVersiWA = Date.now();
    }
    return versi;
}

function jadwalkanReconnect(jedaKhususMs = null) {
    if (timerReconnect) return;
    const jeda = jedaKhususMs ?? JEDA_RECONNECT_MS[Math.min(percobaanReconnect, JEDA_RECONNECT_MS.length - 1)];
    percobaanReconnect += 1;
    console.log(`⏳ Menghubungkan kembali dalam ${Math.round(jeda / 1000)} detik...`);
    timerReconnect = setTimeout(() => {
        timerReconnect = null;
        connectToWhatsApp().catch((err) => {
            console.error('[Baileys] Gagal memulai ulang koneksi:', err.message);
            jadwalkanReconnect();
        });
    }, jeda);
}

let sockAktif = null;
let sedangMenghubungkan = false;

function tutupSocketLama(sockLama) {
    if (!sockLama) return;
    try {
        sockLama.ev.removeAllListeners('connection.update');
        sockLama.ev.removeAllListeners('creds.update');
        sockLama.ev.removeAllListeners('messages.upsert');
        sockLama.ev.removeAllListeners('messaging-history.set');
    } catch (_) {}
    try {
        if (typeof sockLama.end === 'function') {
            sockLama.end(undefined);
        } else if (sockLama.ws && typeof sockLama.ws.close === 'function') {
            sockLama.ws.close();
        }
    } catch (_) {}
}

async function connectToWhatsApp() {
    if (sedangMenghubungkan) {
        return;
    }
    sedangMenghubungkan = true;
    try {
        if (!sudahLogWhitelist) {
            sudahLogWhitelist = true;
            if (!WHITELIST.nomorSet.size && !WHITELIST.jidLangsungSet.size && !WHITELIST.grupSet.size) {
                console.warn('⚠️ PERINGATAN: NOMOR_KAMU belum diatur di .env. Bot tidak akan membalas nomor mana pun sampai NOMOR_KAMU diisi.');
            } else {
                console.log(`🔒 Whitelist aktif (${WHITELIST.nomorSet.size} nomor, ${WHITELIST.grupSet.size} grup).`);
            }
        }

        const authCwd = path.resolve('auth_info');
        const authDir = path.resolve(__dirname, 'auth_info');
        if (authCwd !== authDir && fs.existsSync(authCwd) && fs.existsSync(authDir)) {
            console.warn(
                `⚠️ PERINGATAN: Ditemukan 2 folder auth_info sekaligus (${authCwd} dan ${authDir})! ` +
                'Hapus salah satunya agar tidak menjalankan 2 sesi WhatsApp berbeda (balasan ganda).'
            );
        }
        const folderAuth = fs.existsSync('auth_info') ? 'auth_info' : authDir;
        const { state, saveCreds } = await useMultiFileAuthState(folderAuth);
        const silentLogger = pino({ level: 'silent' });
        const version = await ambilVersiWA();
        if (version) {
            console.log(`📡 Menggunakan protokol WA Web v${version.join('.')}`);
        }

        // Pastikan socket sebelumnya benar-benar dilepas agar listener tidak menumpuk saat reconnect
        if (sockAktif) {
            tutupSocketLama(sockAktif);
            sockAktif = null;
        }

        const opsiSocket = {
            auth: state,
            logger: silentLogger
        };
        if (version) {
            opsiSocket.version = version;
        }
        const sock = makeWASocket(opsiSocket);
        sockAktif = sock;

        sock.ev.on('connection.update', (update) => {
            if (sock !== sockAktif) return;
            const { connection, lastDisconnect, qr } = update;

            if (qr) {
                percobaanReconnect = 0;
                console.log('\n--- SCAN QR CODE INI DENGAN WHATSAPP NOMOR KEDUA ---');
                qrcode.generate(qr, { small: true });
            }

            if (connection === 'close') {
                hentikanPenjadwalPengingat();
                hentikanLoopGame();
                tutupSocketLama(sock);
                if (sockAktif === sock) {
                    sockAktif = null;
                }
                const err = lastDisconnect?.error;
                const statusCode = err?.output?.statusCode;
                const alasan = err?.message || 'alasan tidak diketahui';
                console.log(`Koneksi terputus (kode ${statusCode ?? '-'}): ${alasan}.`);

                if (statusCode === DisconnectReason.loggedOut) {
                    console.warn(`⚠️ Sesi WhatsApp keluar (loggedOut). Hapus folder "${folderAuth}" lalu jalankan ulang bot untuk scan QR.`);
                    return;
                }
                if (statusCode === 405) {
                    // Versi WA Web ditolak server -> paksa ambil ulang dari sumber alternatif saat reconnect
                    versiWACache = null;
                    waktuAmbilVersiWA = 0;
                    utamakanWaWeb = !utamakanWaWeb;
                }
                if (statusCode === DisconnectReason.connectionReplaced) {
                    console.warn('⚠️ Koneksi digantikan sesi lain (kemungkinan ada proses node lama yang masih aktif). Jalankan: pkill -f node');
                    jadwalkanReconnect(15000);
                    return;
                }
                jadwalkanReconnect();
            } else if (connection === 'open') {
                percobaanReconnect = 0;
                console.log(`✅ Bot WhatsApp Baileys berhasil terhubung! (Mode: ${ASK_AKTIF ? 'AI-First Terpadu' : 'Legacy'} | PID: ${process.pid} | Auth: ${path.resolve(folderAuth)})`);
                mulaiPenjadwalPengingat(sock);
                if (ASK_AKTIF) {
                    eksekusiPollGame(sock).catch(() => {});
                }
            }
        });

        sock.ev.on('creds.update', () => {
            if (sock !== sockAktif) return;
            saveCreds();
        });

        sock.ev.on('messaging-history.set', ({ chats = [], messages: histMessages = [] }) => {
            if (sock !== sockAktif || !ASK_AKTIF || !ASK_SYNC_HISTORY) return;
            const petaNamaGrup = new Map();
            for (const c of chats || []) {
                const cid = c?.id || '';
                const nama = String(c?.name || c?.subject || '').trim();
                if (cid.endsWith('@g.us') && nama) {
                    petaNamaGrup.set(cid, nama);
                }
            }
            const perGrup = new Map();
            for (const hmsg of histMessages || []) {
                const cid = hmsg?.key?.remoteJid || '';
                if (!cid || !cid.endsWith('@g.us')) continue;
                const inner = bukaIsiPesan(hmsg.message);
                if (!inner) continue;
                const teksHist = ambilTeksDariIsi(inner);
                if (!teksHist) continue;
                const sJid = hmsg.key?.participant || hmsg.key?.participantAlt || '';
                const sName = hmsg.pushName || normalisasiNomor(hmsg.key?.participantAlt || sJid) || 'Anggota';
                if (!perGrup.has(cid)) perGrup.set(cid, []);
                perGrup.get(cid).push({
                    msg_id: hmsg.key?.id || '',
                    sender_jid: sJid,
                    sender_name: sName,
                    text: teksHist,
                    ts: konversiTimestampKeWibIso(hmsg.messageTimestamp)
                });
            }
            if (!perGrup.size) return;
            (async () => {
                let totalMasuk = 0;
                for (const [cid, listPesan] of perGrup.entries()) {
                    const namaG = petaNamaGrup.get(cid) || ambilNamaGrupCache(sock, cid);
                    for (let i = 0; i < listPesan.length; i += 300) {
                        const chunk = listPesan.slice(i, i + 300);
                        try {
                            const resB = await postApiJson('/ask/record_batch', {
                                chat_id: cid,
                                chat_name: namaG,
                                is_group: true,
                                messages: chunk
                            }, 30000);
                            totalMasuk += Number(resB?.inserted || 0);
                        } catch (errB) {
                            console.warn(`[Ask History] Gagal sinkron batch ${cid}:`, errB.message);
                            break;
                        }
                    }
                }
                if (totalMasuk > 0) {
                    console.log(`📚 [Ask History] Tersinkron ${totalMasuk} pesan baru dari ${perGrup.size} grup ke arsip SQLite.`);
                }
            })().catch(() => {});
        });

        sock.ev.on('messages.upsert', async ({ messages, type }) => {
            if (sock !== sockAktif) return;
            if (type !== 'notify') return;

            for (const msg of messages) {
                if (msg.key.fromMe) continue;
                if (sudahDiprosesPesan(msg.key?.id)) continue;

            const from = msg.key.remoteJid;
            if (!from || from === 'status@broadcast') continue;

            const isiPesan = bukaIsiPesan(msg.message);
            if (!isiPesan) continue;

            const isGroup = from.endsWith('@g.us');
            const isOwner = apakahOwner(msg);
            // Simpan JID pribadi owner yang valid sebagai tujuan pengingat proaktif, DM approval & memori AI
            if (isOwner && !isGroup) {
                jidChatOwnerTerakhir = from;
                if (!jidTujuanPengingat || from.endsWith('@s.whatsapp.net')) {
                    jidTujuanPengingat = from;
                }
            }
            const senderJid = isGroup
                ? (msg.key.participant || msg.key.participantAlt || from)
                : from;
            const senderPhone = normalisasiNomor(
                isGroup
                    ? (msg.key.participantAlt || msg.key.participant || '')
                    : (msg.key.remoteJidAlt || from)
            );
            const senderName = msg.pushName || '';
            const { teks, contextInfo, quotedText } = ambilInfoPesan(isiPesan);

            if (ASK_AKTIF) {
                const botIds = identitasBot(sock);
                // Rekam seluruh chat grup ke memori SQLite tanpa memblokir socket (termasuk output bot game)
                if (isGroup && teks) {
                    const chatName = ambilNamaGrupCache(sock, from);
                    postApiJson('/ask/record', {
                        chat_id: from,
                        msg_id: msg.key.id || '',
                        sender_jid: senderJid,
                        sender_name: senderName,
                        phone: senderPhone,
                        text: teks,
                        chat_name: chatName,
                        ts: konversiTimestampKeWibIso(msg.messageTimestamp)
                    }, 10000).catch((err) => {
                        console.warn('[Ask Record]', err.message);
                    });

                    // Jika grup ini sedang dalam sesi Auto-Play aktif, teruskan pesan ke mesin keputusan lokal
                    if (sesiGameGrupAktif.has(from)) {
                        postApiJson('/game/event', {
                            chat_id: from,
                            msg_id: msg.key.id || '',
                            sender_jid: senderJid,
                            sender_name: senderName,
                            sender_phone: senderPhone,
                            text: teks,
                            quoted_stanza_id: contextInfo?.stanzaId || '',
                            mentioned_jids: Array.isArray(contextInfo?.mentionedJid) ? contextInfo.mentionedJid : [],
                            bot_phone: botIds.phoneDigits,
                            bot_lid: botIds.lidBase,
                            msg_key: msg.key || null
                        }, 15000)
                            .then(async (resEvt) => {
                                if (resEvt?.owner_dm) {
                                    await kirimLaporanGameOwner(sock, resEvt.owner_dm);
                                }
                                sinkronGrupGameAktif(sock, resEvt?.active_groups, Boolean(resEvt?.game_session_active));
                            })
                            .catch((errEvt) => {
                                console.warn('[AutoGame Event]', errEvt.message);
                            });
                    }
                }

                const taggedBot = apakahTagBot(sock, contextInfo);
                const replyKeBot = apakahReplyKeBot(sock, contextInfo);
                let tanpaTagAwal = (teks || '').trim();
                if (botIds.phoneDigits) {
                    tanpaTagAwal = tanpaTagAwal.replace(new RegExp(`^@${botIds.phoneDigits}\\b[:\\s,-]*`, 'i'), '').trim();
                }
                if (botIds.lidBase) {
                    tanpaTagAwal = tanpaTagAwal.replace(new RegExp(`^@${botIds.lidBase}\\b[:\\s,-]*`, 'i'), '').trim();
                }

                const jalaniClear = async (jumlah, targetMsgId) => {
                    try {
                        const resLookup = await postApiJson('/ask/clear_lookup', {
                            chat_id: from,
                            jumlah,
                            target_wa_msg_id: targetMsgId || ''
                        }, 15000);
                        const items = Array.isArray(resLookup.items) ? resLookup.items : [];
                        const terhapusIds = [];
                        for (const item of items) {
                            try {
                                await sock.sendMessage(from, { delete: item.key });
                                terhapusIds.push(item.id);
                            } catch (errDel) {
                                console.warn('[Clear] Gagal hapus pesan WA:', errDel.message);
                            }
                        }
                        if (terhapusIds.length) {
                            await postApiJson('/ask/mark_cleared', { ids: terhapusIds }, 10000);
                            const sClr = await sock.sendMessage(from, { text: `🧹 Dihapus ${terhapusIds.length} pesan jawaban AI.` }, { quoted: msg });
                            catatPesanBotTerkirim(sClr);
                        } else {
                            const sInfo = await sock.sendMessage(from, { text: 'ℹ️ Tidak ditemukan pesan jawaban AI yang bisa dihapus.' }, { quoted: msg });
                            catatPesanBotTerkirim(sInfo);
                        }
                    } catch (err) {
                        await sock.sendMessage(from, { text: `⚠️ Gagal menghapus pesan AI: ${err.message}` }, { quoted: msg });
                    }
                };

                const jalaniApproval = async (code, setuju) => {
                    try {
                        await sock.sendPresenceUpdate('composing', from).catch(() => {});
                        const resApp = await postApiJson('/ask/approve', { code, setuju }, ASK_TIMEOUT_MS);
                        if (resApp.ok && resApp.aksi === 'approved' && resApp.chat_id) {
                            const reqNama = resApp.requester_name ? `@${resApp.requester_name} ` : '';
                            const pesertaApp = Array.isArray(resApp.participants) ? resApp.participants.slice() : [];
                            if (resApp.requester_jid && resApp.requester_name) {
                                pesertaApp.push({
                                    jid: resApp.requester_jid,
                                    display_name: resApp.requester_name,
                                    push_name: resApp.requester_name
                                });
                            }
                            await kirimBalasanAsk(
                                sock,
                                resApp.chat_id,
                                {
                                    ...resApp,
                                    participants: pesertaApp,
                                    teks: reqNama ? `${reqNama}${resApp.teks || ''}` : (resApp.teks || '')
                                },
                                null,
                                msg.key.id || '',
                                String(resApp.chat_id).endsWith('@g.us')
                            );
                        }
                        const sApp = await sock.sendMessage(from, { text: resApp.pesan || 'Selesai.' }, { quoted: msg });
                        catatPesanBotTerkirim(sApp);
                    } catch (err) {
                        const pesanErr = err?.name === 'AbortError'
                            ? '⏱️ Permintaan persetujuan melewati batas waktu tunggu. Silakan ulangi sebentar lagi.'
                            : `⚠️ Gagal memproses persetujuan: ${err.message}`;
                        await sock.sendMessage(from, { text: pesanErr }, { quoted: msg });
                    } finally {
                        await sock.sendPresenceUpdate('paused', from).catch(() => {});
                    }
                };

                const jalaniAsk = async (promptOverride = null) => {
                    const aktifDiChat = sedangAskPerChat.get(from) || 0;
                    if (aktifDiChat >= MAKS_ASK_SERENTAK_CHAT) {
                        await sock.sendMessage(
                            from,
                            { text: '⏳ Masih ada permintaan yang sedang diproses di chat ini. Tunggu sebentar.' },
                            { quoted: msg }
                        );
                        return;
                    }

                    const promptAsk = promptOverride !== null ? promptOverride : bersihkanPemicuAsk(teks, sock);
                    const inboxFiles = [];
                    const mediaObj = isiPesan.imageMessage || isiPesan.documentMessage || isiPesan.audioMessage;
                    if (mediaObj) {
                        try {
                            const buffer = await downloadMediaMessage(
                                { ...msg, message: isiPesan },
                                'buffer',
                                {},
                                { logger: silentLogger, reuploadRequest: sock.updateMediaMessage }
                            );
                            if (buffer.length > MAKS_MEDIA_ASK_BYTE) {
                                await sock.sendMessage(from, { text: '⚠️ Ukuran file inbox terlalu besar (maksimal 25 MB).' }, { quoted: msg });
                                return;
                            }
                            const defaultName = isiPesan.imageMessage
                                ? 'gambar.jpg'
                                : isiPesan.audioMessage
                                    ? 'audio.ogg'
                                    : 'dokumen.bin';
                            inboxFiles.push({
                                filename: mediaObj.fileName || defaultName,
                                mime_type: mediaObj.mimetype || 'application/octet-stream',
                                data_base64: buffer.toString('base64')
                            });
                        } catch (errDl) {
                            console.warn('[Ask Inbox] Gagal unduh lampiran:', errDl.message);
                        }
                    }

                    if (!promptAsk && !inboxFiles.length && !quotedText) {
                        await sock.sendMessage(
                            from,
                            { text: 'Kirim pesan, foto, voice note, atau dokumen untuk mulai mengobrol.' },
                            { quoted: msg }
                        );
                        return;
                    }

                    sedangAskPerChat.set(from, (sedangAskPerChat.get(from) || 0) + 1);
                    try {
                        await sock.sendPresenceUpdate('composing', from).catch(() => {});
                        const peserta = isGroup ? await ambilPesertaGrup(sock, from) : [];
                        const resAsk = await postApiJson('/ask/query', {
                            chat_id: from,
                            msg_id: msg.key?.id || '',
                            is_group: isGroup,
                            sender_jid: senderJid,
                            sender_name: senderName || senderPhone || 'Pengguna',
                            is_owner: isOwner,
                            prompt_text: promptAsk,
                            reply_context: quotedText,
                            inbox_files: inboxFiles,
                            participants: peserta
                        }, ASK_TIMEOUT_MS);

                        if (resAsk.status === 'disabled' || resAsk.status === 'duplicate') {
                            return;
                        }
                        await kirimBalasanAsk(sock, from, resAsk, msg, msg.key.id || '', isGroup);
                        if (Array.isArray(resAsk.active_game_groups) || typeof resAsk.game_session_active === 'boolean') {
                            sinkronGrupGameAktif(sock, resAsk.active_game_groups, Boolean(resAsk.game_session_active));
                        }
                        if (resAsk.status === 'needs_approval' && resAsk.owner_dm && jidTujuanPengingat) {
                            sock.sendMessage(jidTujuanPengingat, { text: resAsk.owner_dm })
                                .then((sentDm) => catatPesanBotTerkirim(sentDm))
                                .catch((errDm) => {
                                    console.warn('[Ask Approval DM]', errDm.message);
                                });
                        }
                    } catch (errAsk) {
                        console.error('[Ask Error]', errAsk.message);
                        const pesanGagal = errAsk?.name === 'AbortError'
                            ? '⏱️ Permintaan melewati batas waktu tunggu. Coba kirim ulang atau ringkas pertanyaanmu.'
                            : '⚠️ Sistem AI sedang mengalami gangguan sementara. Coba lagi sebentar.';
                        await sock.sendMessage(from, { text: pesanGagal }, { quoted: msg });
                    } finally {
                        const sisaAktif = (sedangAskPerChat.get(from) || 1) - 1;
                        if (sisaAktif <= 0) {
                            sedangAskPerChat.delete(from);
                        } else {
                            sedangAskPerChat.set(from, sisaAktif);
                        }
                        await sock.sendPresenceUpdate('paused', from).catch(() => {});
                    }
                };

                // 1. Aksi kontekstual via Reply (Owner): "ok"/"tolak" pada DM approval, kategori/#gN pada notif bank, "hapus" pada jawaban AI
                const aksiReply = deteksiBalasanKontekstual(tanpaTagAwal, quotedText, isOwner, replyKeBot);
                if (aksiReply) {
                    if (aksiReply.tipe === 'approve') {
                        await jalaniApproval(aksiReply.code, aksiReply.setuju);
                        continue;
                    }
                    if (aksiReply.tipe === 'clear_quoted') {
                        await jalaniClear(1, contextInfo?.stanzaId || '');
                        continue;
                    }
                    if (aksiReply.tipe === 'proses') {
                        try {
                            const respCtx = await fetchDenganTimeout(`${API_URL}/proses`, {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ teks: aksiReply.teks, pengirim: from, mode_dm_ask: false, is_owner: isOwner })
                            }, 30000);
                            const dataCtx = await respCtx.json();
                            await kirimBalasan(sock, from, dataCtx);
                            if (dataCtx?.balasan) {
                                postApiJson('/ask/record', {
                                    chat_id: from,
                                    msg_id: `ctx_${msg.key?.id || Date.now()}`,
                                    sender_jid: 'assistant:aksi',
                                    sender_name: 'Notifikasi Bot',
                                    phone: '',
                                    text: dataCtx.balasan
                                }, 10000).catch(() => {});
                            }
                        } catch (errCtx) {
                            await sock.sendMessage(from, { text: `⚠️ Gagal memproses aksi cepat: ${errCtx.message}` }, { quoted: msg });
                        }
                        continue;
                    }
                }

                // 1b. Perintah /bantuan (/help, /menu): menampilkan menu berbeda untuk Owner vs Non-Owner
                const jenisSlash = klasifikasiPerintahSlash(tanpaTagAwal);
                if (jenisSlash === 'bantuan') {
                    try {
                        const respHelp = await fetchDenganTimeout(`${API_URL}/proses`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ teks: '/bantuan', pengirim: from, mode_dm_ask: false, is_owner: isOwner })
                        }, 15000);
                        const dataHelp = await respHelp.json();
                        if (dataHelp.balasan) {
                            const sHelp = await sock.sendMessage(from, { text: dataHelp.balasan }, { quoted: msg });
                            catatPesanBotTerkirim(sHelp);
                        }
                    } catch (errHelp) {
                        await sock.sendMessage(from, { text: `⚠️ Gagal memuat menu bantuan: ${errHelp.message}` }, { quoted: msg });
                    }
                    continue;
                }

                // Tolak perintah slash khusus Owner bila dikirim oleh Non-Owner (DM atau saat tag/reply di grup)
                if (!isOwner && (jenisSlash === 'admin_ask' || jenisSlash === 'owner_slash' || jenisSlash === 'game_local')) {
                    if (!isGroup || taggedBot || replyKeBot) {
                        const sTolak = await sock.sendMessage(
                            from,
                            { text: '🔒 Perintah ini khusus untuk Owner. Ketik /bantuan untuk melihat fitur yang bisa kamu gunakan.' },
                            { quoted: msg }
                        );
                        catatPesanBotTerkirim(sTolak);
                    }
                    continue;
                }

                // 1c. Perintah lokal instan /game & /stopgame (khusus Owner, 0 ms tanpa cloud AI)
                if (jenisSlash === 'game_local' && isOwner) {
                    try {
                        const resGame = await postApiJson('/game/control', {
                            chat_id: from,
                            is_group: isGroup,
                            is_owner: true,
                            teks: tanpaTagAwal
                        }, 15000);
                        sinkronGrupGameAktif(sock, resGame?.active_groups, Boolean(resGame?.game_session_active));
                        if (resGame?.teks) {
                            const sGm = await sock.sendMessage(from, { text: resGame.teks }, { quoted: msg });
                            catatPesanBotTerkirim(sGm);
                        }
                    } catch (errGame) {
                        await sock.sendMessage(from, { text: `⚠️ Gagal memproses perintah /game: ${errGame.message}` }, { quoted: msg });
                    }
                    continue;
                }

                // 2. Perintah admin /ask off|on, /clear [n], /persona, /setuju, /tolak (khusus Owner)
                if (/^\/ask\s+(on|off)(?:\s+(all|semua))?$/i.test(tanpaTagAwal)) {
                    if (!isOwner) continue;
                    const cocokToggle = tanpaTagAwal.match(/^\/ask\s+(on|off)(?:\s+(all|semua))?$/i);
                    try {
                        const resToggle = await postApiJson('/ask/toggle', {
                            chat_id: from,
                            enabled: cocokToggle[1].toLowerCase() === 'on',
                            is_global: Boolean(cocokToggle[2])
                        }, 15000);
                        const sTog = await sock.sendMessage(from, { text: resToggle.teks || 'Status /ask diperbarui.' }, { quoted: msg });
                        catatPesanBotTerkirim(sTog);
                    } catch (err) {
                        await sock.sendMessage(from, { text: `⚠️ Gagal mengubah status /ask: ${err.message}` }, { quoted: msg });
                    }
                    continue;
                }

                if (/^\/clear(?:\s+(\d+))?$/i.test(tanpaTagAwal)) {
                    if (!isOwner) continue;
                    const cocokClear = tanpaTagAwal.match(/^\/clear(?:\s+(\d+))?$/i);
                    const jumlah = cocokClear[1] ? parseInt(cocokClear[1], 10) : 1;
                    await jalaniClear(jumlah, contextInfo?.stanzaId || '');
                    continue;
                }

                if (/^\/persona(?:\s+([\s\S]+))?$/i.test(tanpaTagAwal)) {
                    if (!isOwner) continue;
                    const cocokPersona = tanpaTagAwal.match(/^\/persona(?:\s+([\s\S]+))?$/i);
                    const argP = (cocokPersona[1] || '').trim();
                    let aksi = 'get';
                    let teksP = '';
                    if (/^reset$/i.test(argP)) {
                        aksi = 'reset';
                    } else if (/^set\s+([\s\S]+)$/i.test(argP)) {
                        aksi = 'set';
                        teksP = argP.replace(/^set\s+/i, '').trim();
                    } else if (argP) {
                        aksi = 'set';
                        teksP = argP;
                    }
                    try {
                        const resP = await postApiJson('/ask/persona', { aksi, teks: teksP }, 15000);
                        const sPer = await sock.sendMessage(from, { text: resP.teks || '' }, { quoted: msg });
                        catatPesanBotTerkirim(sPer);
                    } catch (err) {
                        await sock.sendMessage(from, { text: `⚠️ Gagal memproses /persona: ${err.message}` }, { quoted: msg });
                    }
                    continue;
                }

                if (/^\/(setuju|tolak)\s+(\S+)/i.test(tanpaTagAwal)) {
                    if (!isOwner) continue;
                    const cocokApp = tanpaTagAwal.match(/^\/(setuju|tolak)\s+(\S+)/i);
                    await jalaniApproval(cocokApp[2], cocokApp[1].toLowerCase() === 'setuju');
                    continue;
                }

                // 3. Mode AI-First Terpadu:
                //    - Di DM (Owner maupun Non-Owner): seluruh teks (termasuk /saldo, /out, !deep), foto (struk/pertanyaan),
                //      voice note, dan dokumen langsung masuk ke AI tunggal tanpa parser/scanner terpisah.
                //    - Di GRUP: dipicu saat /ask, @tag bot, atau reply pesan bot sebelumnya.
                const adaKontenAi = Boolean(
                    teks ||
                    isiPesan.imageMessage ||
                    isiPesan.documentMessage ||
                    isiPesan.audioMessage ||
                    quotedText
                );
                const isAskSlash = /^\/ask(?:@\S+)?(?:\s|$)/i.test(tanpaTagAwal) || /^\/ask(?:@\S+)?(?:\s|$)/i.test(teks);
                const isTriggerGrup = isGroup && (taggedBot || replyKeBot || isAskSlash);
                const isTriggerDm = !isGroup && adaKontenAi;

                if (isTriggerDm || isTriggerGrup) {
                    await jalaniAsk();
                }

                // Saat AI-First aktif, JANGAN pernah jatuh ke jalur commandset legacy ("Pesan tidak dikenali")
                continue;
            }

            if (!apakahDiizinkan(msg)) {
                console.log(`[Abaikan] Pesan dari pengirim tidak terdaftar: ${from}`);
                continue;
            }

            // Simpan JID pribadi yang valid sebagai tujuan pengingat proaktif
            if (!from.endsWith('@g.us') && (!jidTujuanPengingat || from.endsWith('@s.whatsapp.net'))) {
                jidTujuanPengingat = from;
            }

            // 1. Foto (Scan Struk Belanja)
            if (isiPesan.imageMessage) {
                const caption = isiPesan.imageMessage.caption || '';
                const mimeType = isiPesan.imageMessage.mimetype || 'image/jpeg';
                console.log(`[Foto Masuk dari ${from}]: caption="${caption}"`);
                try {
                    await sock.sendPresenceUpdate('composing', from).catch(() => {});
                    const buffer = await downloadMediaMessage(
                        { ...msg, message: isiPesan },
                        'buffer',
                        {},
                        { logger: silentLogger, reuploadRequest: sock.updateMediaMessage }
                    );
                    if (buffer.length > MAKS_MEDIA_BYTE) {
                        await sock.sendMessage(from, { text: '⚠️ Ukuran foto terlalu besar (maksimal 10 MB).' });
                        continue;
                    }
                    const response = await fetchDenganTimeout(`${API_URL}/proses_media`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            jenis: 'gambar',
                            mime_type: mimeType,
                            data_base64: buffer.toString('base64'),
                            caption,
                            pengirim: from
                        })
                    }, 60000);
                    const data = await response.json();
                    await kirimBalasan(sock, from, data);
                } catch (error) {
                    console.error('Gagal memproses foto:', error.message);
                    await sock.sendMessage(from, { text: '⚠️ Gagal memproses foto struk. Coba kirim ulang.' });
                } finally {
                    await sock.sendPresenceUpdate('paused', from).catch(() => {});
                }
                continue;
            }

            // 2. Voice Note / Audio
            if (isiPesan.audioMessage) {
                const mimeType = isiPesan.audioMessage.mimetype || 'audio/ogg; codecs=opus';
                console.log(`[Voice Note Masuk dari ${from}]: ${mimeType}`);
                try {
                    await sock.sendPresenceUpdate('composing', from).catch(() => {});
                    const buffer = await downloadMediaMessage(
                        { ...msg, message: isiPesan },
                        'buffer',
                        {},
                        { logger: silentLogger, reuploadRequest: sock.updateMediaMessage }
                    );
                    if (buffer.length > MAKS_MEDIA_BYTE) {
                        await sock.sendMessage(from, { text: '⚠️ Ukuran voice note terlalu besar (maksimal 10 MB).' });
                        continue;
                    }
                    const response = await fetchDenganTimeout(`${API_URL}/proses_media`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            jenis: 'audio',
                            mime_type: mimeType,
                            data_base64: buffer.toString('base64'),
                            caption: '',
                            pengirim: from
                        })
                    }, 60000);
                    const data = await response.json();
                    await kirimBalasan(sock, from, data);
                } catch (error) {
                    console.error('Gagal memproses voice note:', error.message);
                    await sock.sendMessage(from, { text: '⚠️ Gagal memproses voice note. Coba kirim ulang.' });
                } finally {
                    await sock.sendPresenceUpdate('paused', from).catch(() => {});
                }
                continue;
            }

            // 3. Pesan Teks
            const text = isiPesan.conversation || isiPesan.extendedTextMessage?.text || '';
            if (!text) continue;
            console.log(`[Pesan Masuk dari ${from}]: ${text}`);

            try {
                const response = await fetchDenganTimeout(`${API_URL}/proses`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ teks: text, pengirim: from, mode_dm_ask: false, is_owner: apakahOwner(msg) })
                }, 45000);

                const data = await response.json();
                await kirimBalasan(sock, from, data);
            } catch (error) {
                console.error('Gagal menghubungi API Python:', error.message);
                if (error?.name === 'AbortError') {
                    await sock.sendMessage(from, { text: '⏱️ Permintaan melewati batas waktu tunggu. Coba lagi sebentar.' }).catch(() => {});
                }
            }
            }
        });
    } finally {
        sedangMenghubungkan = false;
    }
}

module.exports = {
    ASK_AKTIF,
    normalisasiNomor,
    apakahOwner,
    apakahDiizinkan,
    identitasBot,
    apakahTagBot,
    apakahReplyKeBot,
    deteksiBalasanKontekstual,
    apakahCaptionUntukAsk,
    bersihkanPemicuAsk,
    klasifikasiPerintahSlash,
    sudahDiprosesPesan,
    siapkanMentionTeks,
    ambilTeksDariIsi,
    konversiTimestampKeWibIso,
    ambilInfoPesan,
    bukaIsiPesan
};

if (require.main === module) {
    const pidLockFile = path.resolve(__dirname, '.baileys.pid');
    const cekProsesGanda = () => {
        try {
            if (!fs.existsSync(pidLockFile)) return;
            const lama = parseInt(fs.readFileSync(pidLockFile, 'utf8').trim(), 10);
            if (!lama || lama === process.pid) return;
            process.kill(lama, 0);
            // Pada Linux/Termux, pastikan PID lama benar-benar proses node/index.js
            const procCmd = `/proc/${lama}/cmdline`;
            if (fs.existsSync(procCmd)) {
                const cmdline = fs.readFileSync(procCmd, 'utf8');
                if (/node|index\.js/i.test(cmdline)) {
                    console.error(
                        `⛔ Bot WhatsApp Baileys SUDAH berjalan di proses lain (PID ${lama})! ` +
                        'Hentikan proses lama dulu agar balasan tidak ganda.'
                    );
                    process.exit(1);
                }
                return;
            }
            console.warn(
                `⚠️ PERINGATAN: Terdeteksi proses lain yang mungkin masih aktif (PID ${lama}). ` +
                'Jika balasan ganda, tutup terminal bot lama lalu jalankan ulang.'
            );
        } catch (_) {
            // PID lama sudah tidak hidup -> lanjut menimpa file lock
        }
    };
    const hapusPidLock = () => {
        try {
            if (fs.existsSync(pidLockFile)) {
                const isi = parseInt(fs.readFileSync(pidLockFile, 'utf8').trim(), 10);
                if (isi === process.pid) fs.unlinkSync(pidLockFile);
            }
        } catch (_) {}
    };

    cekProsesGanda();
    try {
        fs.writeFileSync(pidLockFile, String(process.pid), 'utf8');
    } catch (_) {}

    process.on('unhandledRejection', (reason) => {
        console.error('[Baileys][UnhandledRejection]', reason?.message || reason);
    });
    process.on('uncaughtException', (err) => {
        console.error('[Baileys][UncaughtException]', err?.stack || err?.message || err);
    });

    const tutupRapi = (sinyal) => {
        console.log(`[Baileys] Menerima ${sinyal}, menutup penjadwal...`);
        hentikanPenjadwalPengingat();
        hentikanLoopGame();
        if (timerReconnect) {
            clearTimeout(timerReconnect);
            timerReconnect = null;
        }
        tutupSocketLama(sockAktif);
        sockAktif = null;
        hapusPidLock();
        process.exit(0);
    };
    process.on('SIGINT', () => tutupRapi('SIGINT'));
    process.on('SIGTERM', () => tutupRapi('SIGTERM'));
    process.on('exit', hapusPidLock);

    connectToWhatsApp().catch((err) => {
        console.error('[Baileys] Gagal menghubungkan ke WhatsApp:', err.message);
        jadwalkanReconnect();
    });
}