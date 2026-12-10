<?php
// Nastavení serveru statistiky SPM (https://spm.vopravil.cz).
// Při vydání nové verze upravte SPM_LATEST_VERSION, SPM_DOWNLOAD_URL a SPM_RELEASE_NOTES
// a nahrajte zip do složky download/.

declare(strict_types=1);

if (!defined('SPM_WEB')) {
    http_response_code(403);
    exit;
}

// --- aktuální verze aplikace (odpověď na hlášení – upozornění na aktualizaci) ---
const SPM_LATEST_VERSION = '0.1.36';
const SPM_DOWNLOAD_URL = 'https://spm.vopravil.cz/download/SPM-0.1.36.zip';
const SPM_RELEASE_NOTES = "Sdílené šablony: odběr na stejné cestě jako u vydavatele sleduje jeho cestu – když "
    . "vydavatel šablonu přesune (např. do složky nové verze Cimatronu), nabídne se přesun odběru spolu "
    . "s aktualizacemi, jakmile je nová verze nainstalovaná. Na staré cestě šablona zůstane; sledování "
    . "lze vypnout v Upravit….\n"
    . "Sdílené šablony: referenční cestu mění jen vydavatel; Zveřejňovat odtud… s jinou cestou se zeptá, "
    . "zda ji změnit.\n"
    . "Sdílené šablony: seznam položek odlišuje šipkou a barvou, co zveřejňuji (nahoru), co odebírám "
    . "(dolů) a s čím nic nedělám; popisek (odběr) se po přihlášení odběru hned obnoví.\n"
    . "Oprava: dlouhý rozbalený strom souborů projektu po návratu do aplikace (obnovení seznamu) "
    . "občas skočil úplně nahoru – teď zůstane na místě i s výběrem a rozbalením složek.\n"
    . "Ve verzi 0.1.35: Sdílené šablony – u složky lze zvolit, které soubory se sdílejí – všechny, všechny "
    . "kromě vybraných přípon, nebo jen vybrané přípony (např. pdf; ini), s náhledem počtu souborů. "
    . "Systémové soubory (desktop.ini, Thumbs.db, ~\$…, *.tmp) se nesdílejí nikdy.\n"
    . "Ve verzi 0.1.35: Sdílené šablony – aktualizace složky u odběratele se slučuje – přepíší se jen "
    . "soubory šablony, do Koše jdou jen ty, které ze šablony zmizely; vlastní soubory odběratele ve "
    . "složce zůstanou.\n"
    . "Ve verzi 0.1.35: databáze sdíleného prostoru je v nové verzi – aktualizujte SPM na všech "
    . "počítačích, které sdílené šablony používají (starší verze prostor přeskočí).\n"
    . "Ve verzi 0.1.34: Sdílené šablony – oprava: odběr šablony typu soubor do existující složky (např. "
    . "na Plochu bez názvu souboru) složku nahradil a přesunul do Koše. Teď se odmítne, okno doplní "
    . "název souboru a nechá cestu zkontrolovat.\n"
    . "Ve verzi 0.1.34: Sdílené šablony – před nahrazením existujícího souboru se aplikace zeptá; "
    . "domovskou složku, Plochu, Dokumenty, kořen disku a jejich nadřazené složky nenahradí nikdy.\n"
    . "Ve verzi 0.1.34: Sdílené šablony – kontrola při otevření okna běží na pozadí (aplikace nezamrzne "
    . "při pomalé síti), okno se otevře i při nedostupném prostoru; opravy úprav položek.\n"
    . "Ve verzi 0.1.33: Sdílené šablony – úprava existující položky (Upravit… nebo dvojklik): název, "
    . "popis, referenční cesta pro nové odběratele a vlastní cesta, odkud se nahrává / kam se stahuje.\n"
    . "Ve verzi 0.1.33: Sdílené šablony – Zveřejňovat odtud…: nahrávat revize existující položky "
    . "z jiného počítače (např. po ztrátě nastavení), s potvrzením a upozorněním na další vydavatele.\n"
    . "Ve verzi 0.1.33: Sdílené šablony – změněné vlastní šablony a novější odebírané se nabízejí už při "
    . "otevření okna, ne až po jeho zavření.\n"
    . "Ve verzi 0.1.32: Nová funkce Sdílené šablony – zveřejnění souboru nebo složky (např. šablony, "
    . "vzorové sestavy) v síťovém prostoru, ostatní si je mohou odebírat a dostávat upozornění na novou "
    . "revizi – nezávisle na záložkách projektů.\n"
    . "Ve verzi 0.1.32: Kopírovat cestu u souboru kopíruje jen cestu ke složce, ve které leží (bez názvu "
    . "souboru).\n"
    . "Ve verzi 0.1.32: Nový adresní řádek nad stromem záložky Složka a Tento počítač – ukazuje cestu "
    . "nakliknuté položky, po vložení cesty (např. zkopírované jinde) se strom rozbalí a přesune na ni.\n";

// --- data ---
// Složka s databází (SQLite). Nejlépe mimo veřejnou složku webu; když to hosting neumožní,
// zůstane v data/ (přístup zakazuje data/.htaccess).
define('SPM_DATA_DIR', __DIR__ . '/data');

// Tajný řetězec pro hash IP adres (omezení zneužití) je v secret.php – ten se do gitu
// nedává (.gitignore), nahrává se jen na hosting. Chybí-li, hlášení se nezapisují.
if (is_file(__DIR__ . '/secret.php')) {
    require __DIR__ . '/secret.php';
}

// --- ochrana proti falešným datům ---
const SPM_MAX_NEW_PER_IP = 20;     // nových instalací z jedné IP adresy za den
const SPM_MAX_NEW_PER_DAY = 500;   // nových instalací celkem za den
const SPM_REAL_USER_DAYS = 2;      // za skutečného uživatele se počítá až po N různých dnech

const SPM_TIMEZONE = 'Europe/Prague';
