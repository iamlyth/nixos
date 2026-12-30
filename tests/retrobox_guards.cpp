// Built against the same RapidJSON as ES-DE. Run in an empty temporary directory.
#include "Retrobox.h"
#include <cassert>
#include <filesystem>
#include <fstream>
#include <iostream>
using namespace Retrobox;

int main() {
    assert(romId("715") == 715);
    for (auto s : {"", "0", "-715", "715x", " 715", "9999999999999"}) assert(!romId(s));
    const std::string hash(32, 'a');
    const auto accepted = [&](std::string fields, bool archive = false) {
        return confirmedUpload("{\"id\":5," + fields + "}", 715, archive ? "" : "autosave", "gambatte", hash);
    };
    const std::string fields = R"("rom_id":715,"emulator":"gambatte","content_hash":")" + hash + "\"";
    assert(accepted(fields + R"(,"slot":"autosave")") == 5);
    assert(accepted(fields + R"(,"slot":null)", true) == 5);
    assert(!accepted(fields + R"(,"slot":"autosave")", true));
    assert(!accepted(fields + R"(,"slot":"other")"));
    assert(!accepted(fields + R"(,"slot":"autosave","core":"wrong")"));
    assert(!accepted(R"("rom_id":715)"));
    for (auto word : {"715", "gambatte", "aaaa"}) {
        auto wrong = fields;
        wrong[wrong.find(word)] = '1';
        assert(!accepted(wrong + R"(,"slot":"autosave")"));
    }
    namespace fs = std::filesystem;
    const fs::path path = "saves/n64/Game.srm";
    fs::create_directories(path.parent_path());
    std::ofstream(path) << "unclaimed";
    assert(!bindSave(path, 715)); // cannot inherit a leftover from another ROM
    fs::remove(path);
    assert(bindSave(path, 715));
    std::ofstream(path) << "original";
    assert(bindSave(path, 715));
    assert(!bindSave(path, 716)); // old game no longer installed
    assert(!bindSave(path, 0));
    std::ofstream("incoming") << "PK\003\004oops";
    assert(!validPayload("incoming"));
    std::ofstream("incoming") << "updated!";
    assert(validPayload("incoming"));
    assert(backupRaw(path, "incoming"));
    std::string prev;
    std::ifstream(path.string() + ".previous") >> prev;
    assert(prev == "original");
    std::ofstream("incoming") << "trunc";
    assert(!backupRaw(path, "incoming"));
    std::cout << "Save identity and upload checks passed\n";
}
