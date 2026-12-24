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
const SYNC_HISTORY = !['0', 'false', 'no', 'off'].includes(
    (process.env.SYNC_HISTORY || process.env.ASK_SYNC_HISTORY || 'true').trim().toLowerCase()
);
const MAKS_DOKUMEN_TXT_BYTE = 25 * 1024 * 1024; // 25 MB untuk Export Chat WA (.txt)
const OWNER_LIDS_FILE = path.resolve(__dirname, '.owner_lids.json');

// Perintah klasik bot yang langsung jalan di grup mana pun (anti-bentrok /saldo & /menu bot teman)
const PERINTAH_GRUP_AMAN = new Set([
    '/bantuan', '/cuaca', '/weather',
    '/play', '/pause', '/stop', '/next', '/skip', '/prev', '/lagu', '/musik', '/music'
]);

// Daftar lengkap perintah klasik bot (langsung di DM / WHITELIST_GRUP, atau lewat `/bot ...` di grup mana pun)
const PERINTAH_KLASIK_BOT = new Set([
    '/out', '/qris', '/in', '/masuk', '/transfer', '/tf', '/tarik', '/topup',
    '/saldo', '/rekap', '/grafik', '/chart', '/cari_transaksi', '/caritransaksi', '/transaksi',
    '/tagihan', '/rutin', '/gmail', '/koreksi',
    '/play', '/pause', '/stop', '/next', '/skip', '/prev', '/lagu', '/musik', '/music',
    '/pintasan', '/batas', '/hariini', '/riwayat', '/undo',
    '/ingatkan', '/remind', '/deadline', '/morgana', '/tugas',
    '/cuaca', '/weather', '/pagi', '/malam',
    '/catat', '/ide', '/catatan', '/cari', '/todo',
    '/bantuan', '/help', '/menu'
]);

function normalisasiNomor(teks) {
    if (!teks) return '';
    const sebelumAt = teks.split('@')[0].split(':')[0];
    let digit = sebelumAt.replace(/\D/g, '');
    if (digit.startsWith('0')) {
        digit = '62' + digit.slice(1);
    }
    return digit;
}

function normalisasiLid(jid) {
    if (!jid || !String(jid).endsWith('@lid')) return '';
    const base = String(jid).split('@')[0].split(':')[0].trim();
    return base ? `${base}@lid` : '';
}

function muatOwnerLidsTersimpan() {
    try {
        if (!fs.existsSync(OWNER_LIDS_FILE)) return [];
        const data = JSON.parse(fs.readFileSync(OWNER_LIDS_FILE, 'utf8'));
        return Array.isArray(data) ? data.map(normalisasiLid).filter(Boolean) : [];
    } catch (_) {
        return [];
    }
}

function simpanOwnerLids(lidSet) {
    try {
        const arr = Array.from(lidSet).map(normalisasiLid).filter(Boolean);
        fs.writeFileSync(OWNER_LIDS_FILE, JSON.stringify(arr, null, 2), 'utf8');
    } catch (_) {}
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
            const lidNorm = normalisasiLid(entri);
            if (lidNorm) jidLangsungSet.add(lidNorm);
        } else {
            const norm = normalisasiNomor(entri);
            if (norm) {
                nomorSet.add(norm);
                if (!nomorUtama) nomorUtama = norm;
            }
        }
    }

    for (const lid of muatOwnerLidsTersimpan()) {
        jidLangsungSet.add(lid);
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
const sesiGameGrupAktif = new Set();
let timerGamePoll = null;
let sedangPollGame = false;

function apakahOwner(msg, whitelist = WHITELIST) {
    const remoteJid = msg?.key?.remoteJid || '';
    if (!remoteJid || remoteJid === 'status@broadcast') return false;
    if (whitelist.nomorSet.size === 0 && whitelist.jidLangsungSet.size === 0) return false;
    const kandidat = remoteJid.endsWith('@g.us')
        ? [msg.key.participant, msg.key.participantAlt, msg.key.participantPn, msg.participant].filter(Boolean)
        : [remoteJid, msg.key.remoteJidAlt].filter(Boolean);
    return kandidat.some((jid) => {
        const lidNorm = normalisasiLid(jid);
        return (
            whitelist.jidLangsungSet.has(jid) ||
            (lidNorm && whitelist.jidLangsungSet.has(lidNorm)) ||
            whitelist.nomorSet.has(normalisasiNomor(jid))
        );
    });
}

function pelajariLidOwner(msg, whitelist = WHITELIST, simpanKeDisk = true) {
    if (!apakahOwner(msg, whitelist)) return false;
    const remoteJid = msg?.key?.remoteJid || '';
    const kandidat = remoteJid.endsWith('@g.us')
        ? [msg.key.participant, msg.key.participantAlt, msg.participant].filter(Boolean)
        : [remoteJid, msg.key.remoteJidAlt].filter(Boolean);
    let berubah = false;
    for (const jid of kandidat) {
        const lidNorm = normalisasiLid(jid);
        if (lidNorm && !whitelist.jidLangsungSet.has(lidNorm)) {
            whitelist.jidLangsungSet.add(lidNorm);
            berubah = true;
        }
    }
    if (berubah && simpanKeDisk) {
        simpanOwnerLids(whitelist.jidLangsungSet);
    }
    return berubah;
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

    if (remoteJid.endsWith('@g.us')) {
        if (!WHITELIST.grupSet.has(remoteJid)) return false;
        if (WHITELIST.nomorSet.size === 0 && WHITELIST.jidLangsungSet.size === 0) return true;
        return apakahOwner(msg, WHITELIST);
    }

    return apakahOwner(msg, WHITELIST);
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

let botLidTerekam = '';

function identitasBot(sock) {
    const idRaw = sock?.user?.id || sock?.authState?.creds?.me?.id || '';
    const lidRaw = sock?.user?.lid || sock?.authState?.creds?.me?.lid || botLidTerekam || '';
    const phoneDigits = normalisasiNomor(idRaw);
    const lidBase = lidRaw ? String(lidRaw).split('@')[0].split(':')[0] : '';
    if (lidBase && !botLidTerekam) {
        botLidTerekam = `${lidBase}@lid`;
    }
    return { idRaw, lidRaw, phoneDigits, lidBase };
}

function deteksiBalasanKontekstual(teks, quotedText, isOwner) {
    if (!isOwner || !quotedText) return null;
    const low = String(teks || '').trim().toLowerCase().replace(/\s+/g, ' ');
    if (!low) return null;

    // Reply notifikasi transaksi Gmail Bank (#g12) untuk koreksi kategori / undo langsung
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

    return null;
}

function ekstrakPerintahBotPrefix(teks) {
    const m = String(teks || '').trim().match(/^\/bot(?:@\S+)?\s+([\s\S]+)$/i);
    if (!m) return '';
    const isi = m[1].trim();
    if (!isi) return '';
    if (isi.startsWith('/')) return isi;
    const kataPertama = isi.split(/\s+/, 1)[0].toLowerCase();
    if (PERINTAH_KLASIK_BOT.has(`/${kataPertama}`)) {
        return `/${isi}`;
    }
    return isi;
}

function klasifikasiPerintahSlash(teks) {
    const bersih = String(teks || '').trim();
    if (!bersih.startsWith('/')) return null;
    if (/^\/(?:bantuan|help|menu)(?:@\S+)?$/i.test(bersih)) return 'bantuan';
    if (/^\/(?:gm|game|auto|stopgame|stopauto)(?:@\S+)?(?:\s|$)/i.test(bersih)) return 'game_local';
    if (/^\/bot(?:@\S+)?(?:\s|$)/i.test(bersih)) return 'bot_prefix';
    const token = bersih.split(/\s+/, 1)[0].split('@', 1)[0].toLowerCase();
    if (PERINTAH_KLASIK_BOT.has(token)) return 'owner_slash';
    return 'unknown_slash';
}

function apakahDokumenExportTxt(docMsg) {
    if (!docMsg || typeof docMsg !== 'object') return false;
    const nama = String(docMsg.fileName || '').trim().toLowerCase();
    const mime = String(docMsg.mimetype || '').trim().toLowerCase();
    return nama.endsWith('.txt') || mime.startsWith('text/plain');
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
        isiPesan?.stickerMessage?.contextInfo ||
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

async function muatInfoGrup(sock, groupJid, paksa = false) {
    if (!groupJid || !groupJid.endsWith('@g.us')) return { subject: '', participants: [] };
    const cached = cacheMetadataGrup.get(groupJid);
    if (!paksa && cached && (Date.now() - cached.waktu) < CACHE_METADATA_GRUP_MS) {
        return cached;
    }
    try {
        const meta = await sock.groupMetadata(groupJid);
        const subject = String(meta?.subject || '').trim();
        const participants = [];
        let ownerLidBerubah = false;
        const botPhoneOwn = identitasBot(sock).phoneDigits;

        for (const p of meta?.participants || []) {
            const jid = String(p?.id || '');
            const lidField = String(p?.lid || '');
            const phone = normalisasiNomor(p?.phoneNumber || (jid.endsWith('@s.whatsapp.net') ? jid : ''));
            if (phone && botPhoneOwn && phone === botPhoneOwn && !botLidTerekam) {
                for (const kandBotLid of [jid, lidField]) {
                    const lnBot = normalisasiLid(kandBotLid);
                    if (lnBot) {
                        botLidTerekam = lnBot;
                        break;
                    }
                }
            }
            if (phone && WHITELIST.nomorSet.has(phone)) {
                for (const kandLid of [jid, lidField]) {
                    const ln = normalisasiLid(kandLid);
                    if (ln && !WHITELIST.jidLangsungSet.has(ln)) {
                        WHITELIST.jidLangsungSet.add(ln);
                        ownerLidBerubah = true;
                    }
                }
            }
            if (jid) {
                participants.push({
                    jid,
                    phone,
                    display_name: p?.notify || p?.name || '',
                    push_name: ''
                });
            }
        }
        if (ownerLidBerubah) {
            simpanOwnerLids(WHITELIST.jidLangsungSet);
            console.log(`🔑 [Owner LID] Otomatis mempelajari LID Owner dari grup "${subject || groupJid}".`);
        }
        if (participants.length) {
            postApiJson('/game/sync_participants', { chat_id: groupJid, participants }, 10000).catch(() => {});
        }

        if (!cacheMetadataGrup.has(groupJid) && cacheMetadataGrup.size >= CACHE_METADATA_GRUP_MAX) {
            const kunciTerlama = cacheMetadataGrup.keys().next().value;
            if (kunciTerlama !== undefined) cacheMetadataGrup.delete(kunciTerlama);
        }
        const entry = { waktu: Date.now(), subject, participants };
        cacheMetadataGrup.set(groupJid, entry);
        return entry;
    } catch (_) {
        return cached || { subject: '', participants: [] };
    }
}

function ambilNamaGrupCache(sock, groupJid) {
    if (!groupJid || !groupJid.endsWith('@g.us')) return '';
    const cached = cacheMetadataGrup.get(groupJid);
    if (cached && (Date.now() - cached.waktu) < CACHE_METADATA_GRUP_MS) {
        return cached.subject || '';
    }
    if (sock && typeof sock.groupMetadata === 'function') {
        muatInfoGrup(sock, groupJid).catch(() => {});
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

async function kirimBalasan(sock, tujuan, data, quotedMsg = null) {
    if (!data) return;
    const opsi = quotedMsg ? { quoted: quotedMsg } : {};
    if (data.gambar_base64) {
        const buffer = Buffer.from(data.gambar_base64, 'base64');
        const sentImg = await sock.sendMessage(tujuan, {
            image: buffer,
            caption: data.caption || data.balasan || ''
        }, opsi);
        catatPesanBotTerkirim(sentImg);
        return;
    }
    if (data.balasan) {
        const sentTxt = await sock.sendMessage(tujuan, { text: data.balasan }, opsi);
        catatPesanBotTerkirim(sentTxt);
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

function apakahSesiGameAktif(msg, activeSet = sesiGameGrupAktif) {
    if (!activeSet || activeSet.size === 0) return false;
    const remoteJid = msg?.key?.remoteJid || '';
    if (!remoteJid || remoteJid === 'status@broadcast') return false;
    if (remoteJid.endsWith('@g.us')) {
        return activeSet.has(remoteJid);
    }
    const kandidat = [remoteJid, msg?.key?.remoteJidAlt].filter(Boolean);
    const kandidatNomor = new Set();
    for (const j of kandidat) {
        if (activeSet.has(j)) return true;
        const lidNorm = normalisasiLid(j);
        if (lidNorm && activeSet.has(lidNorm)) return true;
        if (!j.endsWith('@lid')) {
            const num = normalisasiNomor(j);
            if (num) kandidatNomor.add(num);
        }
    }
    if (kandidatNomor.size > 0) {
        for (const entri of activeSet) {
            if (!entri || entri.endsWith('@g.us') || entri.endsWith('@lid')) continue;
            const numEntri = normalisasiNomor(entri);
            if (numEntri && kandidatNomor.has(numEntri)) return true;
        }
    }
    return false;
}

async function eksekusiPollGame(sock) {
    if (!sock || sock !== sockAktif || sedangPollGame) return;
    sedangPollGame = true;
    try {
        const res = await postApiJson('/game/poll', {}, 15000);
        const actions = Array.isArray(res?.actions) ? res.actions : [];
        const botIds = identitasBot(sock);
        for (const act of actions) {
            if (!act?.chat_id || !act?.text) continue;
            try {
                const opsi = act.reply_msg_key ? { quoted: { key: act.reply_msg_key } } : {};
                const sent = await sock.sendMessage(act.chat_id, { text: act.text }, opsi);
                catatPesanBotTerkirim(sent);
                await postApiJson('/game/sent', {
                    chat_id: act.chat_id,
                    wa_msg_id: sent?.key?.id || `auto_${Date.now()}`,
                    text: act.text,
                    bot_jid: botIds.idRaw,
                    bot_phone: botIds.phoneDigits
                }, 8000).catch(() => {});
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
    if (!sock) return;
    if (timerGamePoll) return;
    timerGamePoll = setInterval(() => {
        eksekusiPollGame(sock).catch(() => {});
    }, 1000);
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
                console.log(`🔒 Whitelist aktif (${WHITELIST.nomorSet.size} nomor Owner, ${WHITELIST.jidLangsungSet.size} LID Owner, ${WHITELIST.grupSet.size} grup whitelist).`);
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
                console.log(`✅ Bot WhatsApp Baileys berhasil terhubung! (Mode: Auto-Play Game Hybrid & Perintah Lokal | PID: ${process.pid} | Auth: ${path.resolve(folderAuth)})`);
                mulaiPenjadwalPengingat(sock);
                eksekusiPollGame(sock).catch(() => {});
            }
        });

        sock.ev.on('creds.update', () => {
            if (sock !== sockAktif) return;
            saveCreds();
        });

        sock.ev.on('messaging-history.set', ({ chats = [], messages: histMessages = [] }) => {
            if (sock !== sockAktif || !SYNC_HISTORY) return;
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
                const botIdsHist = identitasBot(sock);
                const sJid = hmsg.key?.fromMe
                    ? (botIdsHist.idRaw || 'bot:kita')
                    : (hmsg.key?.participant || hmsg.key?.participantAlt || '');
                const sName = hmsg.key?.fromMe
                    ? 'BotKita'
                    : (hmsg.pushName || normalisasiNomor(hmsg.key?.participantAlt || sJid) || 'Anggota');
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
                            const resB = await postApiJson('/game/record_batch', {
                                chat_id: cid,
                                chat_name: namaG,
                                is_group: true,
                                messages: chunk
                            }, 30000);
                            totalMasuk += Number(resB?.inserted || 0);
                        } catch (errB) {
                            console.warn(`[Arsip History] Gagal sinkron batch ${cid}:`, errB.message);
                            break;
                        }
                    }
                }
                if (totalMasuk > 0) {
                    console.log(`📚 [Arsip History] Tersinkron ${totalMasuk} pesan baru dari ${perGrup.size} grup ke arsip SQLite.`);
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
                const { teks, contextInfo, quotedText } = ambilInfoPesan(isiPesan);
                const botIds = identitasBot(sock);

                // Bersihkan tag @bot di awal pesan bila Owner men-tag bot sebelum perintah
                let teksBersih = (teks || '').trim();
                if (botIds.phoneDigits) {
                    teksBersih = teksBersih.replace(new RegExp(`^@${botIds.phoneDigits}\\b[:\\s,-]*`, 'i'), '').trim();
                }
                if (botIds.lidBase) {
                    teksBersih = teksBersih.replace(new RegExp(`^@${botIds.lidBase}\\b[:\\s,-]*`, 'i'), '').trim();
                }

                // Deteksi Owner (mendukung Baileys v7 LID di grup via auto-learning + groupMetadata)
                let isOwner = apakahOwner(msg);
                if (isOwner) {
                    pelajariLidOwner(msg);
                } else if (isGroup && teksBersih.startsWith('/') && String(msg.key?.participant || '').endsWith('@lid')) {
                    await muatInfoGrup(sock, from, !cacheMetadataGrup.has(from));
                    isOwner = apakahOwner(msg);
                }

                const diizinkanDm = isOwner || (!isGroup && apakahDiizinkan(msg));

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
                        ? (msg.key.participantAlt || msg.key.participantPn || msg.key.participant || '')
                        : (msg.key.remoteJidAlt || from)
                );
                const senderName = msg.pushName || '';

                // 1. Rekam seluruh chat grup secara senyap ke SQLite (termasuk output bot game teman & monitor pengumuman bounty)
                if (isGroup && teks) {
                    const chatName = ambilNamaGrupCache(sock, from);
                    postApiJson('/game/record', {
                        chat_id: from,
                        msg_id: msg.key.id || '',
                        sender_jid: senderJid,
                        sender_name: senderName,
                        phone: senderPhone,
                        text: teks,
                        chat_name: chatName,
                        ts: konversiTimestampKeWibIso(msg.messageTimestamp),
                        mentioned_jids: Array.isArray(contextInfo?.mentionedJid) ? contextInfo.mentionedJid : [],
                        bot_phone: botIds.phoneDigits,
                        bot_lid: botIds.lidBase
                    }, 10000)
                        .then(async (resRec) => {
                            if (resRec?.owner_dm) {
                                await kirimLaporanGameOwner(sock, resRec.owner_dm);
                                sinkronGrupGameAktif(sock, resRec?.active_groups, Boolean(resRec?.game_session_active));
                            }
                        })
                        .catch((err) => {
                            console.warn('[Arsip Record]', err.message);
                        });
                }

                // Jika grup ATAU DM bot game ini sedang dalam sesi Auto-Play aktif, teruskan event (termasuk stiker Mines/Tower) ke mesin keputusan
                const teksEventGame = teks || (isiPesan.stickerMessage ? '[STICKER]' : '');
                const dalamSesiGame = Boolean(teksEventGame && apakahSesiGameAktif(msg));
                if (dalamSesiGame) {
                    if (isGroup && !botIds.lidBase) {
                        await muatInfoGrup(sock, from, !cacheMetadataGrup.has(from));
                    }
                    const botIdsEvt = identitasBot(sock);
                    postApiJson('/game/event', {
                        chat_id: from,
                        msg_id: msg.key.id || '',
                        sender_jid: senderJid,
                        sender_name: senderName,
                        sender_phone: senderPhone,
                        text: teksEventGame,
                        quoted_stanza_id: contextInfo?.stanzaId || '',
                        quoted_participant: contextInfo?.participant || '',
                        mentioned_jids: Array.isArray(contextInfo?.mentionedJid) ? contextInfo.mentionedJid : [],
                        bot_phone: botIdsEvt.phoneDigits,
                        bot_lid: botIdsEvt.lidBase,
                        remote_jid_alt: msg.key?.remoteJidAlt || '',
                        msg_key: msg.key || null
                    }, 15000)
                        .then(async (resEvt) => {
                            if (resEvt?.owner_dm) {
                                await kirimLaporanGameOwner(sock, resEvt.owner_dm);
                            }
                            sinkronGrupGameAktif(sock, resEvt?.active_groups, Boolean(resEvt?.game_session_active));
                            if (resEvt?.trigger_poll_ms && Number(resEvt.trigger_poll_ms) > 0) {
                                const jedaP = Math.max(150, Math.min(3500, Number(resEvt.trigger_poll_ms)));
                                setTimeout(() => {
                                    eksekusiPollGame(sock).catch(() => {});
                                }, jedaP);
                            }
                        })
                        .catch((errEvt) => {
                            console.warn('[AutoGame Event]', errEvt.message);
                        });
                }

                // 2. Impor file .txt Export Chat WhatsApp di DM Owner -> langsung masuk arsip SQLite
                if (!isGroup && isOwner && isiPesan.documentMessage) {
                    if (apakahDokumenExportTxt(isiPesan.documentMessage)) {
                        try {
                            await sock.sendPresenceUpdate('composing', from).catch(() => {});
                            const buffer = await downloadMediaMessage(
                                { ...msg, message: isiPesan },
                                'buffer',
                                {},
                                { logger: silentLogger, reuploadRequest: sock.updateMediaMessage }
                            );
                            if (buffer.length > MAKS_DOKUMEN_TXT_BYTE) {
                                const sBig = await sock.sendMessage(from, { text: '⚠️ Ukuran file `.txt` terlalu besar (maksimal 25 MB).' }, { quoted: msg });
                                catatPesanBotTerkirim(sBig);
                                continue;
                            }
                            const resImp = await postApiJson('/game/impor_txt', {
                                filename: isiPesan.documentMessage.fileName || 'export.txt',
                                data_base64: buffer.toString('base64'),
                                nama_arsip: (isiPesan.documentMessage.caption || '').trim(),
                                is_owner: true
                            }, 60000);
                            if (resImp?.teks) {
                                const sImp = await sock.sendMessage(from, { text: resImp.teks }, { quoted: msg });
                                catatPesanBotTerkirim(sImp);
                            }
                        } catch (errImp) {
                            console.error('[Impor TXT]', errImp.message);
                            await sock.sendMessage(from, { text: `⚠️ Gagal mengimpor file .txt: ${errImp.message}` }, { quoted: msg });
                        } finally {
                            await sock.sendPresenceUpdate('paused', from).catch(() => {});
                        }
                        continue;
                    }
                }

                if (!teksBersih) continue;

                // 3. Aksi reply cepat pada notifikasi Gmail Bank (#gN -> kategori / undo) khusus Owner
                const aksiReply = deteksiBalasanKontekstual(teksBersih, quotedText, isOwner);
                if (aksiReply && aksiReply.tipe === 'proses') {
                    try {
                        const dataCtx = await postApiJson('/proses', {
                            teks: aksiReply.teks,
                            pengirim: from,
                            is_owner: true,
                            is_group: isGroup
                        }, 30000);
                        await kirimBalasan(sock, from, dataCtx, msg);
                    } catch (errCtx) {
                        await sock.sendMessage(from, { text: `⚠️ Gagal memproses koreksi cepat: ${errCtx.message}` }, { quoted: msg });
                    }
                    continue;
                }

                const jenisSlash = klasifikasiPerintahSlash(teksBersih);
                const tokenSlash = jenisSlash ? teksBersih.split(/\s+/, 1)[0].split('@', 1)[0].toLowerCase() : '';

                // 4. Penanganan pesan di GRUP: selalu senyap terhadap obrolan biasa & perintah bot teman
                if (isGroup) {
                    if (!isOwner) continue;

                    // 4a. Perintah /gm, /game, /auto, /stopgame, /stopauto langsung jalan di grup mana pun
                    if (jenisSlash === 'game_local') {
                        try {
                            const resGame = await postApiJson('/game/control', {
                                chat_id: from,
                                is_group: true,
                                is_owner: true,
                                teks: teksBersih,
                                bot_phone: botIds.phoneDigits,
                                bot_lid: botIds.lidBase,
                                sender_name: senderName
                            }, 30000);
                            sinkronGrupGameAktif(sock, resGame?.active_groups, Boolean(resGame?.game_session_active));
                            if (resGame?.teks) {
                                const sGm = await sock.sendMessage(from, { text: resGame.teks }, { quoted: msg });
                                catatPesanBotTerkirim(sGm);
                            }
                        } catch (errGame) {
                            await sock.sendMessage(from, { text: `⚠️ Gagal memproses perintah /gm: ${errGame.message}` }, { quoted: msg });
                        }
                        continue;
                    }

                    // 4b. Prefix `/bot <perintah>` -> jalankan perintah keuangan/pribadi apa pun di grup tanpa bentrok bot teman!
                    if (jenisSlash === 'bot_prefix') {
                        const cmdDalam = ekstrakPerintahBotPrefix(teksBersih);
                        if (!cmdDalam) {
                            await sock.sendMessage(from, { text: '💡 Contoh di grup: `/bot saldo`, `/bot out 15rb kopi`, `/bot rekap`, `/bot deadline`.' }, { quoted: msg });
                            continue;
                        }
                        try {
                            const dataBot = await postApiJson('/proses', {
                                teks: cmdDalam,
                                pengirim: from,
                                is_owner: true,
                                is_group: true
                            }, 45000);
                            await kirimBalasan(sock, from, dataBot, msg);
                        } catch (errBot) {
                            await sock.sendMessage(from, { text: `⚠️ Gagal menjalankan /bot: ${errBot.message}` }, { quoted: msg });
                        }
                        continue;
                    }

                    // 4c. Perintah aman langsung di grup mana pun (/bantuan, /cuaca, /play../lagu),
                    //     plus seluruh perintah klasik di grup WHITELIST_GRUP
                    const bolehDiGrup =
                        PERINTAH_GRUP_AMAN.has(tokenSlash) ||
                        (WHITELIST.grupSet.has(from) && PERINTAH_KLASIK_BOT.has(tokenSlash));
                    if (!bolehDiGrup) continue;

                    try {
                        const dataGrp = await postApiJson('/proses', {
                            teks: teksBersih,
                            pengirim: from,
                            is_owner: true,
                            is_group: true
                        }, 45000);
                        if (dataGrp?.dikenal !== false) {
                            await kirimBalasan(sock, from, dataGrp, msg);
                        }
                    } catch (errGrp) {
                        console.error('[Grup Proses]', errGrp.message);
                        if (errGrp?.name === 'AbortError') {
                            await sock.sendMessage(from, { text: '⏱️ Permintaan melewati batas waktu tunggu.' }, { quoted: msg }).catch(() => {});
                        }
                    }
                    continue;
                }

                // 5. Penanganan pesan di DM
                if (!diizinkanDm && dalamSesiGame) continue;
                if (jenisSlash === 'bantuan') {
                    try {
                        const dataHelp = await postApiJson('/proses', {
                            teks: '/bantuan',
                            pengirim: from,
                            is_owner: diizinkanDm,
                            is_group: false
                        }, 15000);
                        await kirimBalasan(sock, from, dataHelp, msg);
                    } catch (errHelp) {
                        await sock.sendMessage(from, { text: `⚠️ Gagal memuat menu bantuan: ${errHelp.message}` }, { quoted: msg });
                    }
                    continue;
                }

                if (!diizinkanDm) {
                    if (jenisSlash) {
                        const sTolak = await sock.sendMessage(
                            from,
                            { text: '🔒 Perintah ini khusus untuk Owner. Ketik /bantuan untuk info bot.' },
                            { quoted: msg }
                        );
                        catatPesanBotTerkirim(sTolak);
                    } else {
                        console.log(`[Abaikan] Pesan DM dari pengirim tidak terdaftar: ${from}`);
                    }
                    continue;
                }

                if (jenisSlash === 'game_local') {
                    try {
                        const resGame = await postApiJson('/game/control', {
                            chat_id: from,
                            is_group: false,
                            is_owner: true,
                            teks: teksBersih,
                            bot_phone: botIds.phoneDigits,
                            bot_lid: botIds.lidBase,
                            sender_name: senderName
                        }, 30000);
                        sinkronGrupGameAktif(sock, resGame?.active_groups, Boolean(resGame?.game_session_active));
                        if (resGame?.teks) {
                            const sGm = await sock.sendMessage(from, { text: resGame.teks }, { quoted: msg });
                            catatPesanBotTerkirim(sGm);
                        }
                    } catch (errGame) {
                        await sock.sendMessage(from, { text: `⚠️ Gagal memproses perintah /gm: ${errGame.message}` }, { quoted: msg });
                    }
                    continue;
                }

                const teksDmFinal = jenisSlash === 'bot_prefix'
                    ? (ekstrakPerintahBotPrefix(teksBersih) || '/bantuan')
                    : teksBersih;

                console.log(`[DM Owner ${from}]: ${teksDmFinal}`);
                try {
                    const dataDm = await postApiJson('/proses', {
                        teks: teksDmFinal,
                        pengirim: from,
                        is_owner: true,
                        is_group: false
                    }, 45000);
                    await kirimBalasan(sock, from, dataDm);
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
    SYNC_HISTORY,
    PERINTAH_GRUP_AMAN,
    PERINTAH_KLASIK_BOT,
    normalisasiNomor,
    normalisasiLid,
    apakahOwner,
    pelajariLidOwner,
    apakahDiizinkan,
    apakahSesiGameAktif,
    identitasBot,
    deteksiBalasanKontekstual,
    ekstrakPerintahBotPrefix,
    klasifikasiPerintahSlash,
    apakahDokumenExportTxt,
    sudahDiprosesPesan,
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
        } catch (_) {}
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