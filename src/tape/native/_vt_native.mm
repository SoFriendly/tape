// Adapted for TAPE: enforce and verify hardware sessions and release thread-local resources.
// Native Apple Silicon VideoToolbox 10-bit HEVC shim for slot-codec.
// Emits/consumes 100% standard Annex-B HEVC Main10 bitstreams.
//
// Optimizations over the original implementation:
//   1. Persistent decode session cache (VTDecompressionSessionCreate is 5-20ms)
//   2. Per-frame callback contexts keep asynchronously decoded output in order
//   3. NEON-vectorized 10-bit <-> 16-bit pixel copies (~4-8x faster than scalar)
//   4. Batch size increased from 16 to 32 frames for better Media Engine utilization
//   5. Removed redundant chroma fill on encode path (encoder ignores chroma anyway)

#import <CoreFoundation/CoreFoundation.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <VideoToolbox/VideoToolbox.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <thread>
#include <vector>

#if defined(__aarch64__)
#include <arm_neon.h>
#define SLOT_HAVE_NEON 1
#endif

namespace {

constexpr uint8_t kAnnexBStart[4] = {0x00, 0x00, 0x00, 0x01};

// ---------------------------------------------------------------------------
// NEON-accelerated 10-bit <-> 16-bit conversion helpers
// ---------------------------------------------------------------------------
// VideoToolbox stores 10-bit samples left-aligned in uint16 (value << 6).
// Our container uses raw 10-bit values [0..1023]. Converting between the two
// is a shift; doing it with NEON beats a scalar loop by ~4-8x on Apple Silicon.

inline void copy_rows_shift6_out(const uint16_t *src, size_t srcStridePx, uint16_t *dst, size_t dstStridePx,
                                 size_t rows, size_t width) noexcept {
  const size_t vecWidth = width & ~static_cast<size_t>(7);
  for (size_t r = 0; r < rows; ++r) {
    const uint16_t *s = src + r * srcStridePx;
    uint16_t *d = dst + r * dstStridePx;
    size_t x = 0;
#if defined(SLOT_HAVE_NEON)
    for (; x < vecWidth; x += 8) {
      uint16x8_t v = vld1q_u16(s + x);
      v = vshrq_n_u16(v, 6);
      vst1q_u16(d + x, v);
    }
#endif
    for (; x < width; ++x)
      d[x] = static_cast<uint16_t>(s[x] >> 6);
  }
}

// Round directly from CoreVideo's high-aligned luma plane. Shift by 8 for
// byte grids (4 luma levels per label) or 13 for the original 8-label codec.
template<unsigned Shift>
inline void copy_labels(const uint16_t *src, size_t stride, uint8_t *dst,
                        size_t rows, size_t width) noexcept {
  for (size_t r = 0; r < rows; ++r) {
    const auto *s = src + r * stride;
    auto *d = dst + r * width;
    size_t x = 0;
#if defined(SLOT_HAVE_NEON)
    for (; x + 8 <= width; x += 8)
      vst1_u8(d + x, vqmovn_u16(vrshrq_n_u16(vld1q_u16(s + x), Shift)));
#endif
    for (; x < width; ++x)
      d[x] = static_cast<uint8_t>(std::min(255u, (s[x] + (1u << (Shift - 1))) >> Shift));
  }
}

inline void copy_rows_shift6_in(const uint16_t *src, size_t srcStridePx, uint16_t *dst, size_t dstStridePx,
                                size_t rows, size_t width) noexcept {
  const size_t vecWidth = width & ~static_cast<size_t>(7);
  for (size_t r = 0; r < rows; ++r) {
    const uint16_t *s = src + r * srcStridePx;
    uint16_t *d = dst + r * dstStridePx;
    size_t x = 0;
#if defined(SLOT_HAVE_NEON)
    for (; x < vecWidth; x += 8) {
      uint16x8_t v = vld1q_u16(s + x);
      v = vshlq_n_u16(v, 6);
      vst1q_u16(d + x, v);
    }
#endif
    for (; x < width; ++x)
      d[x] = static_cast<uint16_t>(s[x] << 6);
  }
}

inline void fill_neutral_chroma(CVPixelBufferRef pb) noexcept {
  if (CVPixelBufferGetPlaneCount(pb) < 2)
    return;
  const size_t uvHeight = CVPixelBufferGetHeightOfPlane(pb, 1);
  const size_t uvRowBytes = CVPixelBufferGetBytesPerRowOfPlane(pb, 1);
  auto *uvBase = static_cast<uint16_t *>(CVPixelBufferGetBaseAddressOfPlane(pb, 1));
  const size_t cols = uvRowBytes / sizeof(uint16_t);
#if defined(SLOT_HAVE_NEON)
  const uint16_t neutral = static_cast<uint16_t>(512u << 6);
  const uint16x8_t vneutral = vdupq_n_u16(neutral);
  for (size_t r = 0; r < uvHeight; ++r) {
    uint16_t *row = uvBase + r * cols;
    size_t x = 0;
    for (; x + 8 <= cols; x += 8)
      vst1q_u16(row + x, vneutral);
    for (; x < cols; ++x)
      row[x] = neutral;
  }
#else
  for (size_t r = 0; r < uvHeight; ++r)
    std::fill_n(uvBase + r * cols, cols, static_cast<uint16_t>(512u << 6));
#endif
}

// ---------------------------------------------------------------------------
// Encoding structures and callbacks
// ---------------------------------------------------------------------------

struct EncodeCapture final {
  std::vector<uint8_t> annexB;
  OSStatus status = noErr;
  bool emitParamSets = false;
};

void encodeCallback(void * /*outputRefCon*/, void *sourceFrameRefCon, OSStatus status,
                    VTEncodeInfoFlags /*infoFlags*/, CMSampleBufferRef sampleBuffer) {
  auto *cap = static_cast<EncodeCapture *>(sourceFrameRefCon);
  if (!cap)
    return;
  if (status != noErr || !sampleBuffer) {
    cap->status = status != noErr ? status : -1;
    return;
  }

  if (cap->emitParamSets) {
    CMFormatDescriptionRef fmt = CMSampleBufferGetFormatDescription(sampleBuffer);
    if (fmt) {
      size_t paramCount = 0;
      if (CMVideoFormatDescriptionGetHEVCParameterSetAtIndex(fmt, 0, nullptr, nullptr, &paramCount, nullptr) == noErr) {
        for (size_t i = 0; i < paramCount; ++i) {
          const uint8_t *ps = nullptr;
          size_t psSize = 0;
          if (CMVideoFormatDescriptionGetHEVCParameterSetAtIndex(fmt, i, &ps, &psSize, nullptr, nullptr) == noErr &&
              ps && psSize > 0) {
            cap->annexB.insert(cap->annexB.end(), kAnnexBStart, kAnnexBStart + 4);
            cap->annexB.insert(cap->annexB.end(), ps, ps + psSize);
          }
        }
      }
    }
  }

  CMBlockBufferRef block = CMSampleBufferGetDataBuffer(sampleBuffer);
  if (!block)
    return;
  size_t totalLen = 0;
  char *dataPtr = nullptr;
  if (CMBlockBufferGetDataPointer(block, 0, nullptr, &totalLen, &dataPtr) != noErr || !dataPtr) {
    cap->status = -2;
    return;
  }

  size_t pos = 0;
  while (pos + 4 <= totalLen) {
    uint32_t naluLen = 0;
    std::memcpy(&naluLen, dataPtr + pos, 4);
    naluLen = CFSwapInt32BigToHost(naluLen);
    pos += 4;
    if (pos + naluLen > totalLen)
      break;
    cap->annexB.insert(cap->annexB.end(), kAnnexBStart, kAnnexBStart + 4);
    cap->annexB.insert(cap->annexB.end(), reinterpret_cast<const uint8_t *>(dataPtr + pos),
                       reinterpret_cast<const uint8_t *>(dataPtr + pos + naluLen));
    pos += naluLen;
  }
}

struct GopRange final {
  uint32_t start = 0;
  uint32_t end = 0;
};

struct LiveEncoder {
  VTCompressionSessionRef session = nullptr;
  uint32_t width = 0, height = 0;
  int64_t pts = 0;
  uint64_t batches = 0;
  ~LiveEncoder() {
    if (session) {
      VTCompressionSessionInvalidate(session);
      CFRelease(session);
    }
  }
  LiveEncoder() = default;
  LiveEncoder(const LiveEncoder &) = delete;
  LiveEncoder &operator=(const LiveEncoder &) = delete;
};

int prepareEncoder(LiveEncoder &encoder, uint32_t width, uint32_t height, float quality) {
  encoder.width = width;
  encoder.height = height;
  auto &session = encoder.session;
  const int32_t pixFmt = kCVPixelFormatType_420YpCbCr10BiPlanarFullRange;
  CFNumberRef pixFmtNum = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &pixFmt);
  CFNumberRef wNum = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &width);
  CFNumberRef hNum = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &height);
  const void *pbKeys[] = {kCVPixelBufferPixelFormatTypeKey, kCVPixelBufferWidthKey, kCVPixelBufferHeightKey};
  const void *pbVals[] = {pixFmtNum, wNum, hNum};
  CFDictionaryRef pbAttrs = CFDictionaryCreate(kCFAllocatorDefault, pbKeys, pbVals, 3,
                                               &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
  CFRelease(pixFmtNum);
  CFRelease(wNum);
  CFRelease(hNum);

  const void *specKeys[] = {kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder};
  const void *specVals[] = {kCFBooleanTrue};
  CFDictionaryRef encSpec = CFDictionaryCreate(kCFAllocatorDefault, specKeys, specVals, 1,
                                               &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);

  OSStatus st = VTCompressionSessionCreate(kCFAllocatorDefault, static_cast<int32_t>(width),
                                           static_cast<int32_t>(height), kCMVideoCodecType_HEVC, encSpec, pbAttrs,
                                           kCFAllocatorDefault, encodeCallback, nullptr, &session);
  CFRelease(pbAttrs);
  CFRelease(encSpec);
  if (st != noErr || !session)
    return st != noErr ? static_cast<int>(st) : -10;

  VTSessionSetProperty(session, kVTCompressionPropertyKey_ProfileLevel, kVTProfileLevel_HEVC_Main10_AutoLevel);
  VTSessionSetProperty(session, kVTCompressionPropertyKey_RealTime, kCFBooleanFalse);
  VTSessionSetProperty(session, kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse);
  const int32_t maxGop = 64;
  CFNumberRef gopNum = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &maxGop);
  VTSessionSetProperty(session, kVTCompressionPropertyKey_MaxKeyFrameInterval, gopNum);
  CFRelease(gopNum);

  const float clampedQ = std::clamp(quality, 0.05f, 1.0f);
  CFNumberRef qNum = CFNumberCreate(kCFAllocatorDefault, kCFNumberFloat32Type, &clampedQ);
  VTSessionSetProperty(session, kVTCompressionPropertyKey_Quality, qNum);
  CFRelease(qNum);

  VTCompressionSessionPrepareToEncodeFrames(session);
  return VTCompressionSessionGetPixelBufferPool(session) ? 0 : -11;
}

int encodeGopRange(const void *yFrames, uint32_t width, uint32_t height, float quality,
                   const std::vector<GopRange> &gops, size_t gopBegin, size_t gopEnd,
                   std::vector<std::vector<uint8_t>> &gopOutputs, bool color, LiveEncoder *persistent = nullptr, bool byteGrid = false) {
  LiveEncoder local;
  if (!persistent) {
    const int status = prepareEncoder(local, width, height, quality);
    if (status != 0) return status;
    persistent = &local;
  }
  auto session = persistent->session;
  CVPixelBufferPoolRef pool = VTCompressionSessionGetPixelBufferPool(session);
  if (!pool) return -11;
  OSStatus st = noErr;
  const void *fpKeys[] = {kVTEncodeFrameOptionKey_ForceKeyFrame};
  const void *fpVals[] = {kCFBooleanTrue};
  CFDictionaryRef keyProps = CFDictionaryCreate(kCFAllocatorDefault, fpKeys, fpVals, 1,
                                                &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);

  int err = 0;
  int64_t &ptsCounter = persistent->pts;
  const size_t frameElems = static_cast<size_t>(width) * height;
  std::vector<std::vector<std::unique_ptr<EncodeCapture>>> gopCaps(gopEnd - gopBegin);

  for (size_t gi = gopBegin; gi < gopEnd && err == 0; ++gi) {
    const GopRange g = gops[gi];
    const uint32_t count = g.end - g.start;
    auto &caps = gopCaps[gi - gopBegin];
    caps.reserve(count);

    for (uint32_t offset = 0; offset < count; ++offset) {
      CVPixelBufferRef pb = nullptr;
      if (CVPixelBufferPoolCreatePixelBuffer(kCFAllocatorDefault, pool, &pb) != kCVReturnSuccess || !pb) {
        err = -12;
        break;
      }
      CVPixelBufferLockBaseAddress(pb, 0);
      auto *yBase = static_cast<uint16_t *>(CVPixelBufferGetBaseAddressOfPlane(pb, 0));
      const size_t yStride = CVPixelBufferGetBytesPerRowOfPlane(pb, 0) / sizeof(uint16_t);
      const size_t stride = color ? frameElems + frameElems / 2 : frameElems;
      const size_t index = static_cast<size_t>(g.start + offset) * stride;
      const uint16_t *src = nullptr;
      if (byteGrid) {
        const uint8_t *grid = static_cast<const uint8_t *>(yFrames) + index;
        for (size_t row = 0; row < height; ++row)
          for (size_t x = 0; x < width; ++x)
            yBase[row * yStride + x] = static_cast<uint16_t>(grid[row * width + x]) << 8;
      } else {
        src = static_cast<const uint16_t *>(yFrames) + index;
        copy_rows_shift6_in(src, width, yBase, yStride, height, width);
      }
      if (color) {
        auto *uv = static_cast<uint16_t *>(CVPixelBufferGetBaseAddressOfPlane(pb, 1));
        size_t row = CVPixelBufferGetBytesPerRowOfPlane(pb, 1) / sizeof(uint16_t);
        copy_rows_shift6_in(src + frameElems, width, uv, row, height / 2, width);
      } else {
        fill_neutral_chroma(pb);
      }
      CVPixelBufferUnlockBaseAddress(pb, 0);

      auto cap = std::make_unique<EncodeCapture>();
      cap->emitParamSets = (offset == 0);
      const CMTime pts = CMTimeMake(ptsCounter++, 30);
      st = VTCompressionSessionEncodeFrame(session, pb, pts, kCMTimeInvalid, offset == 0 ? keyProps : nullptr,
                                           cap.get(), nullptr);
      CVPixelBufferRelease(pb);
      if (st != noErr) {
        err = static_cast<int>(st);
        break;
      }
      caps.push_back(std::move(cap));
    }
  }

  // Drain the Media Engine ONCE across all GOPs assigned to this worker.
  const OSStatus fl = VTCompressionSessionCompleteFrames(session, kCMTimeInvalid);
  // prepareEncoder requires hardware and never changes the session on this
  // handle. Verify the session after the first drain, as for the decoder.
  // Only successful batches increment the counter, so a failure on the
  // first batch cannot suppress the next check.
  if (persistent->batches == 0) {
    CFTypeRef hardware = nullptr;
    if (VTSessionCopyProperty(session, kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder,
                              nullptr, &hardware) != noErr || hardware != kCFBooleanTrue)
      err = -71;
    if (hardware) CFRelease(hardware);
  }
  if (err == 0 && fl != noErr)
    err = static_cast<int>(fl);
  if (err == 0) {
    for (size_t gi = gopBegin; gi < gopEnd && err == 0; ++gi) {
      const auto &caps = gopCaps[gi - gopBegin];
      size_t total = 0;
      for (const auto &c : caps) {
        if (c->status != noErr || c->annexB.empty()) {
          err = c->status != noErr ? static_cast<int>(c->status) : -13;
          break;
        }
        total += c->annexB.size();
      }
      if (err == 0) {
        auto &out = gopOutputs[gi];
        out.reserve(total);
        for (const auto &c : caps)
          out.insert(out.end(), c->annexB.begin(), c->annexB.end());
      }
    }
  }

  CFRelease(keyProps);
  if (!err) ++persistent->batches;
  return err;
}

// ---------------------------------------------------------------------------
// Decoding structures and persistent session cache
// ---------------------------------------------------------------------------

struct DecodeCapture final {
  bool copy = true;
  CVPixelBufferRef pixelBuffer = nullptr;
  OSStatus status = noErr;
};

void decodeCallback(void * /*decompressionRefCon*/, void *sourceFrameRefCon, OSStatus status,
                    VTDecodeInfoFlags /*infoFlags*/, CVImageBufferRef imageBuffer, CMTime /*pts*/,
                    CMTime /*duration*/) {
  auto *cap = static_cast<DecodeCapture *>(sourceFrameRefCon);
  if (!cap)
    return;
  cap->status = status;
  if (cap->copy && status == noErr && imageBuffer) {
    CFRetain(imageBuffer);
    cap->pixelBuffer = imageBuffer;
  }
}

struct AccessUnit final {
  std::vector<std::vector<uint8_t>> paramSets;
  std::vector<uint8_t> hvccFrame;
  bool isKeyFrame = false;
};

// Parse Annex-B HEVC bitstream into per-frame HVCC access units.
std::vector<AccessUnit> parseAnnexBStream(const uint8_t *bytes, size_t n) {
  std::vector<AccessUnit> frames;
  std::vector<std::vector<uint8_t>> curParamSets;
  AccessUnit cur;
  bool hasVcl = false;

  auto flushFrame = [&]() {
    if (!hasVcl)
      return;
    cur.paramSets = curParamSets;
    frames.push_back(std::move(cur));
    cur = AccessUnit{};
    hasVcl = false;
  };

  auto findStart = [&](size_t from, size_t &codeLen) -> size_t {
    size_t p = from;
    while (p + 3 <= n) {
      const auto *hit = static_cast<const uint8_t *>(std::memchr(bytes + p, 0, n - p - 2));
      if (!hit)
        return n;
      p = static_cast<size_t>(hit - bytes);
      if (p + 4 <= n && bytes[p + 1] == 0 && bytes[p + 2] == 0 && bytes[p + 3] == 1) {
        codeLen = 4;
        return p;
      }
      if (p + 3 <= n && bytes[p + 1] == 0 && bytes[p + 2] == 1) {
        codeLen = 3;
        return p;
      }
      ++p;
    }
    return n;
  };

  size_t scLen = 0;
  size_t i = findStart(0, scLen);
  bool resetPsOnNext = false;
  while (i < n) {
    const size_t naluStart = i + scLen;
    size_t nextScLen = 0;
    const size_t next = findStart(naluStart, nextScLen);
    if (naluStart + 2 <= next) {
      const size_t len = next - naluStart;
      const uint8_t naluType = (bytes[naluStart] >> 1) & 0x3Fu;
      if (naluType == 32 || naluType == 33 || naluType == 34) {
        flushFrame();
        if (resetPsOnNext) {
          curParamSets.clear();
          resetPsOnNext = false;
        }
        if (naluType == 32) {
          curParamSets.clear();
        }
        curParamSets.emplace_back(bytes + naluStart, bytes + next);
      } else if (naluType <= 31) {
        const bool firstSlice = (len >= 3) && ((bytes[naluStart + 2] & 0x80u) != 0);
        if (firstSlice && hasVcl)
          flushFrame();
        if (naluType >= 16 && naluType <= 21)
          cur.isKeyFrame = true;
        const uint32_t beLen = CFSwapInt32HostToBig(static_cast<uint32_t>(len));
        const auto *lp = reinterpret_cast<const uint8_t *>(&beLen);
        cur.hvccFrame.insert(cur.hvccFrame.end(), lp, lp + 4);
        cur.hvccFrame.insert(cur.hvccFrame.end(), bytes + naluStart, bytes + next);
        hasVcl = true;
        resetPsOnNext = true;
      }
    }
    i = next;
    scLen = nextScLen;
  }
  flushFrame();
  return frames;
}

// ---------------------------------------------------------------------------
// Persistent decode session cache (per-thread).
//
// VTDecompressionSessionCreate costs ~5-20ms of Media Engine setup. When
// streaming layer-by-layer, creating/destroying a session per layer dominates
// the decode time. We cache one session per (format, width, height) triple
// and reuse it across calls. Sessions are thread-local because VTDecompressionSession
// is not safe for concurrent decode requests from multiple threads.
// ---------------------------------------------------------------------------

struct CachedSession {
  VTDecompressionSessionRef session = nullptr;
  CMVideoFormatDescriptionRef fmt = nullptr;
  uint32_t width = 0;
  uint32_t height = 0;
  std::vector<std::vector<uint8_t>> paramSets;
};

class SessionCache {
public:
  static SessionCache &instance() {
    static SessionCache cache;
    return cache;
  }

  struct SessionAndFmt {
    VTDecompressionSessionRef session;
    CMVideoFormatDescriptionRef fmt;
  };

  SessionAndFmt acquire(const std::vector<std::vector<uint8_t>> &ps, uint32_t width, uint32_t height) {
    // Thread-local cache: each thread gets its own set of sessions.
    struct Sessions : std::vector<CachedSession> {
      ~Sessions() {
        for (auto &cs : *this) {
          VTDecompressionSessionInvalidate(cs.session);
          CFRelease(cs.session);
          CFRelease(cs.fmt);
        }
      }
    };
    thread_local Sessions sessions;
    thread_local std::mutex mu;

    std::lock_guard<std::mutex> lock(mu);

    for (auto &cs : sessions) {
      if (cs.width == width && cs.height == height && cs.paramSets == ps) {
        return {cs.session, cs.fmt};
      }
    }

    CachedSession cs;
    cs.width = width;
    cs.height = height;
    cs.paramSets = ps;

    if (ps.size() < 3)
      return {nullptr, nullptr};

    std::vector<const uint8_t *> ptrs(ps.size());
    std::vector<size_t> sizes(ps.size());
    for (size_t i = 0; i < ps.size(); ++i) {
      ptrs[i] = ps[i].data();
      sizes[i] = ps[i].size();
    }
    OSStatus st = CMVideoFormatDescriptionCreateFromHEVCParameterSets(kCFAllocatorDefault, ps.size(), ptrs.data(),
                                                                      sizes.data(), 4, nullptr, &cs.fmt);
    if (st != noErr || !cs.fmt)
      return {nullptr, nullptr};

    const int32_t pixFmt = kCVPixelFormatType_420YpCbCr10BiPlanarFullRange;
    CFNumberRef pixFmtNum = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &pixFmt);
    const void *dstKeys[] = {kCVPixelBufferPixelFormatTypeKey};
    const void *dstVals[] = {pixFmtNum};
    CFDictionaryRef dstAttrs = CFDictionaryCreate(kCFAllocatorDefault, dstKeys, dstVals, 1,
                                                  &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFRelease(pixFmtNum);

    VTDecompressionOutputCallbackRecord cb{};
    cb.decompressionOutputCallback = decodeCallback;
    cb.decompressionOutputRefCon = nullptr;

    const void *keys[] = {kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder};
    const void *vals[] = {kCFBooleanTrue};
    CFDictionaryRef spec = CFDictionaryCreate(nullptr, keys, vals, 1, &kCFTypeDictionaryKeyCallBacks,
                                               &kCFTypeDictionaryValueCallBacks);
    st = VTDecompressionSessionCreate(kCFAllocatorDefault, cs.fmt, spec, dstAttrs, &cb, &cs.session);
    CFRelease(spec);
    if (st == noErr && cs.session) {
      CFTypeRef hardware = nullptr;
      if (VTSessionCopyProperty(cs.session, kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder,
                                nullptr, &hardware) != noErr || hardware != kCFBooleanTrue) {
        VTDecompressionSessionInvalidate(cs.session);
        CFRelease(cs.session);
        cs.session = nullptr;
      }
      if (hardware) CFRelease(hardware);
    }
    CFRelease(dstAttrs);
    if (st != noErr || !cs.session) {
      if (cs.fmt)
        CFRelease(cs.fmt);
      return {nullptr, nullptr};
    }

    sessions.push_back(std::move(cs));
    return {sessions.back().session, sessions.back().fmt};
  }

private:
  // No shared state — everything is thread_local.
};

int decodeGopRange(const std::vector<AccessUnit> &frames, const std::vector<GopRange> &gops, size_t gopBegin,
                   size_t gopEnd, uint32_t width, uint32_t height, void *output, unsigned labelShift, bool color,
                   uint32_t target = UINT32_MAX) {
  int err = 0;
  const size_t frameElems = static_cast<size_t>(width) * height;
  constexpr uint32_t kBatchSize = 32;

  for (size_t gi = gopBegin; gi < gopEnd && err == 0; ++gi) {
    const GopRange g = gops[gi];
    uint32_t f = g.start;
    while (f < g.end && err == 0) {
      const uint32_t batchEnd = std::min(g.end, f + kBatchSize);
      const uint32_t n = batchEnd - f;
      std::vector<std::unique_ptr<DecodeCapture>> caps;
      caps.reserve(n);
      VTDecompressionSessionRef lastSession = nullptr;

      for (uint32_t idx = f; idx < batchEnd; ++idx) {
        const AccessUnit &au = frames[idx];
        auto [session, fmt] = SessionCache::instance().acquire(au.paramSets, width, height);
        if (!session || !fmt) {
          err = -20;
          break;
        }
        lastSession = session;

        CMBlockBufferRef bb = nullptr;
        OSStatus st = CMBlockBufferCreateWithMemoryBlock(
            kCFAllocatorDefault, const_cast<uint8_t *>(au.hvccFrame.data()), au.hvccFrame.size(), kCFAllocatorNull,
            nullptr, 0, au.hvccFrame.size(), 0, &bb);
        if (st != noErr || !bb) {
          err = st != noErr ? static_cast<int>(st) : -23;
          break;
        }
        CMSampleBufferRef sb = nullptr;
        const size_t ssz = au.hvccFrame.size();
        st = CMSampleBufferCreateReady(kCFAllocatorDefault, bb, fmt, 1, 0, nullptr, 1, &ssz, &sb);
        CFRelease(bb);
        if (st != noErr || !sb) {
          err = st != noErr ? static_cast<int>(st) : -24;
          break;
        }

        auto cap = std::make_unique<DecodeCapture>();
        cap->copy = target == UINT32_MAX || idx == target;
        // Async decode with batched wait: submit frames, then drain in bulk.
        // This is faster than per-frame synchronous decode on the Media Engine.
        st = VTDecompressionSessionDecodeFrame(session, sb, kVTDecodeFrame_EnableAsynchronousDecompression, cap.get(),
                                               nullptr);
        CFRelease(sb);
        if (st != noErr) {
          err = static_cast<int>(st);
          break;
        }
        caps.push_back(std::move(cap));
      }

      // Drain all async frames for this batch.
      if (lastSession)
        VTDecompressionSessionWaitForAsynchronousFrames(lastSession);

      for (size_t k = 0; k < caps.size(); ++k) {
        auto &cap = caps[k];
        if (err == 0) {
          if (cap->status != noErr || (cap->copy && !cap->pixelBuffer)) {
            err = cap->status != noErr ? static_cast<int>(cap->status) : -25;
          } else if (cap->copy) {
            CVPixelBufferLockBaseAddress(cap->pixelBuffer, kCVPixelBufferLock_ReadOnly);
            const auto *yBase = static_cast<const uint16_t *>(CVPixelBufferGetBaseAddressOfPlane(cap->pixelBuffer, 0));
            const size_t yStride = CVPixelBufferGetBytesPerRowOfPlane(cap->pixelBuffer, 0) / sizeof(uint16_t);
            const size_t pbH = CVPixelBufferGetHeightOfPlane(cap->pixelBuffer, 0);
            const size_t pbW = CVPixelBufferGetWidthOfPlane(cap->pixelBuffer, 0);
            if (pbH < height || pbW < width) {
              err = -26;
            } else {
              const size_t stride = color ? frameElems + frameElems / 2 : frameElems;
              const size_t offset = target == UINT32_MAX ? static_cast<size_t>(f + k) * stride : 0;
              if (labelShift == 8) {
                copy_labels<8>(yBase, yStride, static_cast<uint8_t *>(output) + offset, height, width);
              } else if (labelShift == 13) {
                copy_labels<13>(yBase, yStride, static_cast<uint8_t *>(output) + offset, height, width);
              } else {
                uint16_t *dst = static_cast<uint16_t *>(output) + offset;
                copy_rows_shift6_out(yBase, yStride, dst, width, height, width);
                if (color) {
                  auto *uv = static_cast<const uint16_t *>(CVPixelBufferGetBaseAddressOfPlane(cap->pixelBuffer, 1));
                  size_t row = CVPixelBufferGetBytesPerRowOfPlane(cap->pixelBuffer, 1) / sizeof(uint16_t);
                  if (!uv || row < width || CVPixelBufferGetHeightOfPlane(cap->pixelBuffer, 1) < height / 2)
                    err = -27;
                  else
                    copy_rows_shift6_out(uv, row, dst + frameElems, width, height / 2, width);
                }
              }
            }
            CVPixelBufferUnlockBaseAddress(cap->pixelBuffer, kCVPixelBufferLock_ReadOnly);
          }
        }
        if (cap->pixelBuffer) {
          CVPixelBufferRelease(cap->pixelBuffer);
          cap->pixelBuffer = nullptr;
        }
      }
      f = batchEnd;
    }
  }

  return err;
}

} // namespace

extern "C" {

// Pillow supplies 8-bit YCbCr triples. BOX resize rounds after each axis.
// Interleave chroma while widening to the encoder's 10-bit sample layout.
void tape_pack_ycbcr(const uint8_t *src, uint16_t *dst, uint32_t width, uint32_t height) {
  auto *uv = dst + size_t(width) * height;
  for (uint32_t y = 0; y < height; y += 2) {
    auto *a = src + size_t(y) * width * 3;
    auto *b = a + width * 3;
    auto *luma = dst + size_t(y) * width;
    uint32_t x = 0;
#if SLOT_HAVE_NEON
    for (; x + 16 <= width; x += 16) {
      const auto top = vld3q_u8(a + 3 * x);
      const auto bottom = vld3q_u8(b + 3 * x);
      auto store = [](uint16_t *out, uint8x16_t v) {
        vst1q_u16(out, vshll_n_u8(vget_low_u8(v), 2));
        vst1q_u16(out + 8, vshll_n_u8(vget_high_u8(v), 2));
      };
      store(luma + x, top.val[0]);
      store(luma + width + x, bottom.val[0]);
      auto horizontal = [](uint8x16_t row) {
        return vrshrn_n_u16(vpaddlq_u8(row), 1);
      };
      uint16x8x2_t pair;
      for (int c = 0; c < 2; ++c) {
        auto sample = vrhadd_u8(horizontal(top.val[c + 1]), horizontal(bottom.val[c + 1]));
        pair.val[c] = vshll_n_u8(sample, 2);
      }
      vst2q_u16(uv + x, pair);
    }
#endif
    for (; x < width; x += 2) {
      for (unsigned i = 0; i < 2; ++i) {
        luma[x + i] = a[3 * (x + i)] << 2;
        luma[width + x + i] = b[3 * (x + i)] << 2;
        const auto k = 3 * x + i + 1;
        int u = (a[k] + a[k + 3] + 1) >> 1;
        int v = (b[k] + b[k + 3] + 1) >> 1;
        uv[x + i] = ((u + v + 1) >> 1) << 2;
      }
    }
    uv += width;
  }
}

static int encode_frames(const uint16_t *y_frames, uint32_t num_frames, uint32_t width, uint32_t height, float quality,
                       const uint8_t *keyframe_flags, uint8_t **out_buf, size_t *out_len, bool color) {
  if (!y_frames || !out_buf || !out_len || num_frames == 0 || width == 0 || height == 0)
    return -1;
  *out_buf = nullptr;
  *out_len = 0;

  std::vector<GopRange> gops;
  uint32_t curStart = 0;
  for (uint32_t f = 1; f < num_frames; ++f) {
    const bool split = keyframe_flags ? (keyframe_flags[f] != 0) : ((f - curStart) >= 16);
    if (split) {
      gops.push_back({curStart, f});
      curStart = f;
    }
  }
  gops.push_back({curStart, num_frames});

  std::vector<std::vector<uint8_t>> gopOutputs(gops.size());
  const size_t nThreads = std::min<size_t>(2, gops.size());
  std::atomic<int> firstErr{0};

  if (nThreads <= 1) {
    firstErr.store(encodeGopRange(y_frames, width, height, quality, gops, 0, gops.size(), gopOutputs, color));
  } else {
    std::vector<std::thread> workers;
    workers.reserve(nThreads);
    for (size_t t = 0; t < nThreads; ++t) {
      const size_t b = gops.size() * t / nThreads;
      const size_t e = gops.size() * (t + 1) / nThreads;
      workers.emplace_back([&, b, e]() {
        const int rc = encodeGopRange(y_frames, width, height, quality, gops, b, e, gopOutputs, color);
        if (rc != 0) {
          int expected = 0;
          firstErr.compare_exchange_strong(expected, rc);
        }
      });
    }
    for (auto &w : workers)
      w.join();
  }

  if (firstErr.load() != 0)
    return firstErr.load();

  size_t totalBytes = 0;
  for (const auto &g : gopOutputs)
    totalBytes += g.size();
  auto *buf = static_cast<uint8_t *>(std::malloc(totalBytes));
  if (!buf)
    return -2;
  size_t off = 0;
  for (const auto &g : gopOutputs) {
    std::memcpy(buf + off, g.data(), g.size());
    off += g.size();
  }
  *out_buf = buf;
  *out_len = totalBytes;
  return 0;
}

void *tape_live_open(uint32_t width, uint32_t height, float quality) {
  if (!width || !height || width % 2 || height % 2) return nullptr;
  auto encoder = std::make_unique<LiveEncoder>();
  if (prepareEncoder(*encoder, width, height, quality) != 0) return nullptr;
  return encoder.release();
}

static int push_live_frames(void *handle, const void *frames, uint32_t count, uint32_t width,
                            uint32_t height, uint8_t **out, size_t *length, bool byteGrid) {
  auto *encoder = static_cast<LiveEncoder *>(handle);
  if (!encoder || !frames || !count || !out || !length ||
      encoder->width != width || encoder->height != height) return -1;
  std::vector<GopRange> gops = {{0, count}};
  std::vector<std::vector<uint8_t>> data(1);
  const int status = encodeGopRange(frames, width, height, 0, gops, 0, 1, data, !byteGrid, encoder, byteGrid);
  if (status) return status;
  *length = data[0].size();
  *out = static_cast<uint8_t *>(std::malloc(*length));
  if (!*out) return -2;
  std::memcpy(*out, data[0].data(), *length);
  return 0;
}

int tape_live_push(void *handle, const uint16_t *frames, uint32_t count, uint32_t width,
                   uint32_t height, uint8_t **out, size_t *length) {
  return push_live_frames(handle, frames, count, width, height, out, length, false);
}

int tape_live_grid(void *handle, const uint8_t *frames, uint32_t count, uint32_t width,
                   uint32_t height, uint8_t **out, size_t *length) {
  return push_live_frames(handle, frames, count, width, height, out, length, true);
}

// Submit independent single-frame GOPs together, retaining each tile's boundaries.
static int live_tiles(void *handle, const void *frames, uint32_t count, uint32_t width,
                      uint32_t height, uint8_t **out, size_t *lengths, bool byteGrid) {
  auto *encoder = static_cast<LiveEncoder *>(handle);
  if (!encoder || !frames || !count || count > 32 || !out || !lengths ||
      encoder->width != width || encoder->height != height) return -1;
  std::vector<GopRange> gops;
  for (uint32_t i = 0; i < count; ++i) gops.push_back({i, i + 1});
  std::vector<std::vector<uint8_t>> data(count);
  int status = encodeGopRange(frames, width, height, 0, gops, 0, count, data, false, encoder, byteGrid);
  if (status) return status;
  size_t total = 0;
  for (uint32_t i = 0; i < count; ++i) {
    const auto units = parseAnnexBStream(data[i].data(), data[i].size());
    if (units.size() != 1 || !units.front().isKeyFrame || units.front().paramSets.empty()) return -72;
    lengths[i] = data[i].size();
    if (lengths[i] > SIZE_MAX - total) return -2;
    total += lengths[i];
  }
  *out = static_cast<uint8_t *>(std::malloc(total));
  if (!*out) return -2;
  auto *dst = *out;
  for (const auto &tile : data) {
    std::memcpy(dst, tile.data(), tile.size());
    dst += tile.size();
  }
  return 0;
}

int tape_live_tiles(void *handle, const uint8_t *frames, uint32_t count, uint32_t width,
                    uint32_t height, uint8_t **out, size_t *lengths) {
  return live_tiles(handle, frames, count, width, height, out, lengths, true);
}

int tape_live_luma(void *handle, const uint16_t *frames, uint32_t count, uint32_t width,
                   uint32_t height, uint8_t **out, size_t *lengths) {
  return live_tiles(handle, frames, count, width, height, out, lengths, false);
}

uint64_t tape_live_batches(void *handle) {
  return handle ? static_cast<LiveEncoder *>(handle)->batches : 0;
}

void tape_live_close(void *handle) {
  delete static_cast<LiveEncoder *>(handle);
}

int slot_vt_encode_y10(const uint16_t *frames, uint32_t n, uint32_t w, uint32_t h, float quality,
                       const uint8_t *flags, uint8_t **buf, size_t *len) {
  return encode_frames(frames, n, w, h, quality, flags, buf, len, false);
}

int tape_encode_color(const uint16_t *frames, uint32_t n, uint32_t w, uint32_t h, float quality,
                      const uint8_t *flags, uint8_t **buf, size_t *len) {
  if (w % 2 || h % 2) return -1;
  return encode_frames(frames, n, w, h, quality, flags, buf, len, true);
}

static int decode_frames(const uint8_t *annexb, size_t annexb_len, uint32_t expected_frames, uint32_t width,
                       uint32_t height, void *out_y10, uint32_t *out_frames, unsigned labelShift, bool color) {
  if (!annexb || annexb_len == 0 || !out_y10 || !out_frames || expected_frames == 0 || width == 0 || height == 0)
    return -1;
  *out_frames = 0;

  const std::vector<AccessUnit> frames = parseAnnexBStream(annexb, annexb_len);
  if (frames.size() != expected_frames)
    return -3;

  std::vector<GopRange> gops;
  uint32_t curStart = 0;
  for (uint32_t f = 1; f < frames.size(); ++f) {
    if (frames[f].isKeyFrame) {
      gops.push_back({curStart, f});
      curStart = f;
    }
  }
  gops.push_back({curStart, static_cast<uint32_t>(frames.size())});

  // A sequence of independent pages with identical format descriptions can
  // share one async drain. Keep their individual callback destinations.
  if (gops.size() == frames.size() && frames.size() > 1 &&
      std::all_of(frames.begin(), frames.end(), [&](const AccessUnit &au) {
        return au.isKeyFrame && au.paramSets == frames.front().paramSets;
      })) {
    gops = {{0, expected_frames}};
  }

  const size_t nThreads = std::min<size_t>(4, gops.size());
  std::atomic<int> firstErr{0};

  if (nThreads <= 1) {
    firstErr.store(decodeGopRange(frames, gops, 0, gops.size(), width, height, out_y10, labelShift, color));
  } else {
    std::vector<std::thread> workers;
    workers.reserve(nThreads);
    for (size_t t = 0; t < nThreads; ++t) {
      const size_t b = gops.size() * t / nThreads;
      const size_t e = gops.size() * (t + 1) / nThreads;
      workers.emplace_back([&, b, e]() {
        const int rc = decodeGopRange(frames, gops, b, e, width, height, out_y10, labelShift, color);
        if (rc != 0) {
          int expected = 0;
          firstErr.compare_exchange_strong(expected, rc);
        }
      });
    }
    for (auto &w : workers)
      w.join();
  }

  if (firstErr.load() != 0)
    return firstErr.load();
  *out_frames = static_cast<uint32_t>(frames.size());
  return 0;
}

int slot_vt_decode_y10(const uint8_t *stream, size_t len, uint32_t count, uint32_t width,
                           uint32_t height, uint16_t *output, uint32_t *frames) {
  return decode_frames(stream, len, count, width, height, output, frames, 0, false);
}

int slot_vt_decode_labels(const uint8_t *stream, size_t len, uint32_t count, uint32_t width,
                           uint32_t height, uint8_t *output, uint32_t *frames) {
  return decode_frames(stream, len, count, width, height, output, frames, 13, false);
}

int tape_decode_grid(const uint8_t *stream, size_t len, uint32_t count, uint32_t width,
                     uint32_t height, uint8_t *output, uint32_t *frames) {
  return decode_frames(stream, len, count, width, height, output, frames, 8, false);
}

int tape_decode_color(const uint8_t *stream, size_t len, uint32_t count, uint32_t width,
                      uint32_t height, uint16_t *output, uint32_t *frames) {
  if (width % 2 || height % 2) return -1;
  return decode_frames(stream, len, count, width, height, output, frames, 0, true);
}

// TAPE clips use decode order with no reordered pictures. Validate the
// entire frame count, then submit just the dependencies up to this picture.
int tape_decode_color_at(const uint8_t *stream, size_t len, uint32_t count, uint32_t width,
                         uint32_t height, uint16_t *output, uint32_t *decoded, uint32_t target) {
  if (!stream || !len || !output || !decoded || target >= count ||
      !width || !height || width % 2 || height % 2) return -1;
  *decoded = 0;
  const auto frames = parseAnnexBStream(stream, len);
  if (frames.size() != count) return -3;
  uint32_t start = target;
  while (start && !frames[start].isKeyFrame) --start;
  if (!frames[start].isKeyFrame) return -4;
  const int rc = decodeGopRange(frames, {{start, target + 1}}, 0, 1, width, height,
                                output, 0, true, target);
  if (!rc) *decoded = 1;
  return rc;
}

void slot_vt_free(void *ptr) { std::free(ptr); }

} // extern "C"
