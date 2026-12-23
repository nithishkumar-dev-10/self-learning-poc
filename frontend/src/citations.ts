import { safeHttpUrl } from "./api";
import type { Citation, KBEntry } from "./types";

const STOP_WORDS = new Set([
  "about",
  "after",
  "again",
  "also",
  "and",
  "answer",
  "are",
  "can",
  "could",
  "does",
  "don",
  "enough",
  "for",
  "from",
  "have",
  "how",
  "india",
  "information",
  "into",
  "its",
  "more",
  "not",
  "off",
  "on",
  "one",
  "our",
  "please",
  "sorry",
  "that",
  "the",
  "their",
  "them",
  "then",
  "there",
  "these",
  "they",
  "this",
  "those",
  "under",
  "what",
  "when",
  "where",
  "which",
  "who",
  "why",
  "with",
  "would",
  "you",
  "your",
]);

function tokenize(text: string): Set<string> {
  const matches = text.toLowerCase().match(/[a-z0-9]+/g) ?? [];
  return new Set(
    matches.filter((token) => token.length >= 3 && !STOP_WORDS.has(token)),
  );
}

export function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

export function findCitations(
  question: string,
  answer: string,
  entries: KBEntry[],
  maxSources = 3,
): Citation[] {
  const queryTokens = tokenize(`${question} ${answer}`);
  const scored = entries
    .map((entry) => {
      const topicTokens = tokenize(entry.topic);
      const contentTokens = tokenize(entry.content);
      let score = 0;
      for (const token of queryTokens) {
        if (topicTokens.has(token)) {
          score += 3;
        } else if (contentTokens.has(token)) {
          score += 1;
        }
      }
      return { entry, score };
    })
    .filter((item) => item.score >= 2)
    .sort((a, b) => b.score - a.score);

  const citations: Citation[] = [];
  const seen = new Set<string>();

  for (const { entry } of scored) {
    for (const rawUrl of entry.sources) {
      const url = safeHttpUrl(rawUrl);
      if (!url || seen.has(url)) {
        continue;
      }
      seen.add(url);
      citations.push({ url, host: hostOf(url), note: entry.topic });
      if (citations.length >= maxSources) {
        return citations;
      }
    }
  }

  return citations;
}

export function sourceShelf(entries: KBEntry[], maxSources = 3): Citation[] {
  const citations: Citation[] = [];
  const seen = new Set<string>();

  for (const entry of entries) {
    for (const rawUrl of entry.sources) {
      const url = safeHttpUrl(rawUrl);
      if (!url || seen.has(url)) {
        continue;
      }
      seen.add(url);
      citations.push({ url, host: hostOf(url), note: entry.topic });
      if (citations.length >= maxSources) {
        return citations;
      }
    }
  }

  return citations;
}

export function uniqueSourceDomains(
  urls: string[],
): Array<{ url: string; host: string }> {
  const links: Array<{ url: string; host: string }> = [];
  const seenHosts = new Set<string>();

  for (const rawUrl of urls) {
    const url = safeHttpUrl(rawUrl);
    if (!url) {
      continue;
    }
    const host = hostOf(url);
    const key = host.toLowerCase();
    if (!host || seenHosts.has(key)) {
      continue;
    }
    seenHosts.add(key);
    links.push({ url, host });
  }

  return links;
}

export function safeSourceLinks(
  urls: string[],
): Array<{ url: string; host: string }> {
  return uniqueSourceDomains(urls);
}
