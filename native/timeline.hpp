#pragma once
#include "db.hpp"

namespace qc {
string pending(uintptr_t, const Strings& projects, const string& actor);
string history(uintptr_t, const Strings& topics, const string& before, const string& visibility,const string& start);
string preview(uintptr_t, const Json& spec, const string& at);
string proposals(uintptr_t, const string& project, const Strings& layers, const string& only);
string feature_state(uintptr_t, const string& metadata, const string& edits, bool lock);
std::pair<string,bool> begin_review(uintptr_t, const string& actor, const string& request);
string finish_edit(uintptr_t, const string& actor, const string& request, const string& base,
                   bool held, bool merged, const string& before, const string& after);
string finish_decision(uintptr_t, const string& actor, const string& request,
                       const string& topic, const Strings& ids);
}
