// Byte-compatible TVM2/TVM3 packing. The independent Python reader verifies
// every row before publication. Input strings are compact JSON or fragments.
#include <algorithm>
#include <bit>
#include <cstdint>
#include <cstring>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

namespace {
using std::string;
using std::string_view;
using std::vector;

int hexDigit(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  return -1;
}

// Match the leftmost 16 lowercase hex digits or 1-3 decimal digits.
// A decimal with a leading zero or value over 255 stays verbatim.
void split(string_view raw, string &pattern, string &values) {
  pattern.reserve(raw.size());
  for (size_t i = 0; i < raw.size();) {
    if (raw.size() - i >= 16 && hexDigit(raw[i]) >= 0) {
      size_t j = 1;
      while (j < 16 && hexDigit(raw[i+j]) >= 0) ++j;
      if (j == 16) {
        pattern += '\1';
        for (size_t k = 0; k < 16; k += 2)
          values += static_cast<char>(16 * hexDigit(raw[i+k]) + hexDigit(raw[i+k+1]));
        i += 16;
        continue;
      }
    }
    size_t begin = i;
    int value = 0;
    while (i < raw.size() && i - begin < 3 && raw[i] >= '0' && raw[i] <= '9')
      value = value * 10 + (raw[i++] - '0');
    if (begin == i) {
      pattern += raw[i++];
    } else if (value > 255 || (i - begin > 1 && raw[begin] == '0')) {
      pattern.append(raw.substr(begin, i - begin));
    } else {
      values += static_cast<char>(value);
      pattern += '\2';
    }
  }
}

void plainPlane(const vector<string> &rows, string &out) {
  size_t width = 0;
  for (const auto &row : rows) width = std::max(width, row.size());
  out += static_cast<char>(width);
  auto writeMask = [&](uint64_t bits) {
    for (unsigned shift = 0; shift < 64; shift += 8)
      out += static_cast<char>(bits >> shift);
  };
  unsigned char buffers[2][64];
  for (size_t x = 0; x < width; ++x) {
    auto *data = buffers[x % 2];
    const auto *previous = buffers[1 - x % 2];
    uint64_t mask = 1;
    for (size_t i = 0; i < rows.size(); ++i) {
      data[i] = x < rows[i].size() ? static_cast<unsigned char>(rows[i][x]) : 255;
      if (i && data[i] != data[i-1]) mask |= uint64_t{1} << i;
    }
    if (mask == 1) {
      out += '\0';
      out += static_cast<char>(data[0]);
      continue;
    }
    if (x) {
      const auto delta = static_cast<unsigned char>(data[0] - previous[0]);
      size_t i = 1;
      while (i < rows.size() &&
             static_cast<unsigned char>(data[i] - previous[i]) == delta) ++i;
      if (i == rows.size()) {
        out += '\4';
        out += static_cast<char>(delta);
        continue;
      }
    }
    const size_t masked = 8 + std::popcount(mask);
    const size_t cost = std::min(masked, rows.size());
    if (cost > 10) {
      const unsigned char second = data[std::countr_zero(mask - 1)];
      bool binary = true, walk = cost > 17;
      uint64_t up = 0;
      for (uint64_t bits = mask - 1; bits && (binary || walk); bits &= bits - 1) {
        const int i = std::countr_zero(bits);
        if (data[i] != data[0] && data[i] != second) binary = false;
        const int step = data[i] - data[i-1];
        if (step == 1) up |= uint64_t{1} << i;
        else if (step != -1) walk = false;
      }
      if (binary || walk) {
        out += binary ? '\5' : '\6';
        out += static_cast<char>(data[0]);
        if (binary) out += static_cast<char>(second);
        writeMask(mask);
        if (!binary) writeMask(up);
        continue;
      }
    }
    if (1 + (rows.size() + 1) / 2 < cost) {
      const auto [low, high] = std::minmax_element(data, data + rows.size());
      if (*high - *low <= 15) {
        out += '\7';
        out += static_cast<char>(*low);
        for (size_t i = 0; i < rows.size(); i += 2) {
          const int upper = i + 1 < rows.size() ? data[i+1] - *low : 0;
          out += static_cast<char>((data[i] - *low) | (upper << 4));
        }
        continue;
      }
    }
    if (masked < rows.size()) {
      out += '\2';
      writeMask(mask);
      for (; mask; mask &= mask - 1)
        out += static_cast<char>(data[std::countr_zero(mask)]);
    } else {
      out += '\1';
      out.append(reinterpret_cast<const char *>(data), rows.size());
    }
  }
}

void plane(const vector<string> &rows, string &out) {
  const size_t begin = out.size();
  plainPlane(rows, out);
  size_t shortest = static_cast<unsigned char>(out[begin]);
  for (const auto &row : rows) shortest = std::min(shortest, row.size());
  if (!shortest || shortest == static_cast<unsigned char>(out[begin])) return;

  // Match video_columns._plane, including the shortest suffix on ties.
  int gains[255] = {};
  for (size_t i = 1; i < rows.size(); ++i) {
    const auto &a = rows[i-1];
    const auto &b = rows[i];
    if (a.size() == b.size()) continue;
    for (size_t k = 1; k <= shortest; ++k)
      gains[k-1] += (a[a.size()-k] == b[b.size()-k]) -
                    (a[shortest-k] == b[shortest-k]);
  }
  size_t suffix = 0;
  int score = 0, best = 0;
  for (size_t k = 1; k <= shortest; ++k) {
    score += gains[k-1];
    if (score > best) {
      best = score;
      suffix = k;
    }
  }
  if (!suffix) return;
  vector<string> rotated(rows);
  for (auto &row : rotated)
    std::rotate(row.begin(), row.end() - suffix, row.end());
  string candidate;
  plainPlane(rotated, candidate);
  if (candidate.size() + 2 < out.size() - begin) {
    out.resize(begin + 1);
    out += '\3';
    out += static_cast<char>(suffix);
    out.append(candidate, 1);
  }
}
}  // namespace

// Input is count JSON records followed by baseCount dictionary entries,
// each NUL terminated. Views remain valid until both planes are packed.
extern "C" int tape_pack_columns(const char *input, size_t size, size_t count,
                                 size_t baseCount, char *dst, size_t capacity) {
  if (!input || !dst || !count || count > 64 || baseCount > 255) return -1;
  try {
    vector<string_view> words;
    string_view remaining(input, size);
    while (!remaining.empty()) {
      size_t end = remaining.find('\0');
      if (end == string_view::npos || words.size() >= count + baseCount) return -1;
      words.push_back(remaining.substr(0, end));
      remaining.remove_prefix(end + 1);
    }
    if (words.size() != count + baseCount) return -1;
    std::unordered_map<string_view, unsigned> ids;
    for (size_t i = 0; i < baseCount; ++i) ids[words[count + i]] = i;
    vector<string> patterns(count), values(count), codes(count);
    vector<string_view> additions;
    vector<vector<string_view>> fields(count);
    for (size_t i = 0; i < count; ++i) {
      split(words[i], patterns[i], values[i]);
      if (values[i].size() > 255) return 0;
      // Match the same field boundaries as the Python bytes regex.
      string_view p = patterns[i];
      size_t begin = 0, pos = 0;
      while ((pos = p.find('"', pos)) != string_view::npos) {
        size_t end = p.find_first_of("\"\\", pos + 1);
        if (end == string_view::npos) break;
        if (p[end] == '"' && end + 1 < p.size() && p[end+1] == ':') {
          fields[i].push_back(p.substr(begin, pos - begin));
          begin = pos;
          pos = end + 2;
        } else {
          pos = end;
        }
      }
      fields[i].push_back(p.substr(begin));
      if (fields[i].size() > 255) return 0;
      for (auto word : fields[i]) {
        if (ids.try_emplace(word, 0).second) additions.push_back(word);
      }
      if (baseCount + additions.size() > 255) return 0;
    }
    std::sort(additions.begin(), additions.end());
    string out(1, static_cast<char>(additions.size()));
    string_view previous;
    unsigned id = baseCount;
    for (auto word : additions) {
      ids[word] = id++;
      size_t prefix = 0;
      while (prefix < 255 && prefix < previous.size() && prefix < word.size() &&
             previous[prefix] == word[prefix]) ++prefix;
      size_t reference = 0;
      if (id == baseCount + 1) {
        for (size_t i = 0; i < baseCount; ++i) {
          const auto candidate = words[count+i];
          size_t overlap = 0;
          while (overlap < 255 && overlap < candidate.size() && overlap < word.size() &&
                 candidate[overlap] == word[overlap]) ++overlap;
          if (overlap > 1 && overlap > prefix) {
            prefix = overlap;
            reference = i;
          }
        }
      }
      out += static_cast<char>(prefix);
      if (id == baseCount + 1 && prefix) out += static_cast<char>(reference);
      out.append(word.substr(prefix));
      out += '\0';
      previous = word;
    }
    for (size_t i = 0; i < count; ++i)
      for (auto word : fields[i]) codes[i] += static_cast<char>(ids.at(word));
    plane(codes, out);
    plane(values, out);
    if (out.size() > capacity) return 0;
    std::memcpy(dst, out.data(), out.size());
    std::memset(dst + out.size(), 0, capacity - out.size());
    return 1;
  } catch (...) {
    return -1;
  }
}
