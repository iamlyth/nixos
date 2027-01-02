// SPDX-License-Identifier: MIT
#pragma once
#include <rapidjson/document.h>
#include <charconv>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <string>
#include <string_view>

namespace Retrobox {
inline int romId(const std::string& text) {
    int id = 0;
    const char* end = text.data() + text.size();
    const auto parsed = std::from_chars(text.data(), end, id);
    return parsed.ec == std::errc() && parsed.ptr == end && id > 0 ? id : 0;
}

inline bool enabledFor(const char* key, const std::string& name) {
    const char* enabled = std::getenv(key);
    return enabled && !name.empty() &&
        name.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789") == std::string::npos &&
        std::string(enabled).find(":" + name + ":") != std::string::npos;
}

inline bool isNative(const std::string& name) { return enabledFor("RETROBOX_NATIVE", name); }
inline bool snapshots(const std::string& name) { return enabledFor("RETROBOX_SNAPSHOTS", name); }

// Keep Both must not install the server copy on the strength of an unrelated
// upload receipt. RomM SaveSchema calls this field rom_id, not attached_rom_id.
inline int confirmedUpload(const std::string& body, int id, const std::string& slot,
                           const std::string& emulator, const std::string& hash) {
    rapidjson::Document doc;
    doc.Parse(body.data(), body.size());
    const auto matches = [&](const char* key, const std::string& expected) {
        return doc.HasMember(key) && doc[key].IsString() &&
            std::string_view(doc[key].GetString(), doc[key].GetStringLength()) == expected;
    };
    if (doc.HasParseError() || !doc.IsObject() || !doc.HasMember("id") ||
        !doc["id"].IsInt() || doc["id"].GetInt() <= 0 || !doc.HasMember("rom_id") ||
        !doc["rom_id"].IsInt() || doc["rom_id"].GetInt() != id || !doc.HasMember("slot") ||
        !(slot.empty() ? doc["slot"].IsNull() : matches("slot", slot)) ||
        !matches("emulator", emulator) || hash.empty() || !matches("content_hash", hash) ||
        (doc.HasMember("core") && !doc["core"].IsNull() && !matches("core", emulator)))
        return 0;
    return doc["id"].GetInt();
}

namespace fs = std::filesystem;

// RetroArch uses the directory and filename stem, not the RomM ID. Keep the
// binding after uninstall. Never silently adopt an older, unmarked save.
inline bool bindSave(const fs::path& path, int id) {
    try {
        const fs::path marker = path.string() + ".rommid";
        if (fs::exists(fs::symlink_status(path)) && !fs::is_regular_file(fs::symlink_status(path)))
            return false;
        if (fs::exists(fs::symlink_status(marker))) {
            if (!fs::is_regular_file(fs::symlink_status(marker)) || id <= 0) return false;
            std::ifstream in(marker);
            std::string text;
            return std::getline(in, text) && text == std::to_string(id) && in.peek() == EOF;
        }
        if (id <= 0) return true; // unpaired local play cannot claim a cloud save
        if (fs::exists(path)) return false;
        fs::create_directories(path.parent_path());
        const fs::path temp = marker.string() + ".tmp";
        fs::remove(temp);
        std::ofstream out(temp);
        out << id << '\n';
        out.close();
        if (!out) return false;
        fs::rename(temp, marker);
        return true;
    }
    catch (const fs::filesystem_error&) { return false; }
}

// Only raw SRAM or a sealed Retrobox file is valid, never a server ZIP.
inline bool validPayload(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    char magic[4] {};
    in.read(magic, 4);
    return in.gcount() > 0 && !(magic[0] == 'P' && magic[1] == 'K' &&
        ((magic[2] == 3 && magic[3] == 4) || (magic[2] == 5 && magic[3] == 6) ||
         (magic[2] == 7 && magic[3] == 8)));
}

inline bool backupRaw(const fs::path& path, const fs::path& incoming) {
    if (!fs::exists(fs::symlink_status(path))) return true;
    if (!fs::is_regular_file(fs::symlink_status(path)) || fs::file_size(incoming) < fs::file_size(path))
        return false;
    const fs::path temp = path.string() + ".previous.tmp";
    fs::remove(temp);
    fs::copy_file(path, temp);
    fs::rename(temp, path.string() + ".previous");
    return true;
}
} // namespace Retrobox
