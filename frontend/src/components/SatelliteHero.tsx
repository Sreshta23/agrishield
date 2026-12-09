import type { ReactNode } from "react";
import base from "../assets/sentinel2-flood-base.jpg";
import classes from "../assets/sentinel2-flood-classes.png";
import { Brand } from "./ui";

/**
 * Real Sentinel-2 tile (flood event, South Asia, 2022; SWIR-NIR-red composite, 10 m pixels) from the
 * CropDamage-Bench dataset. The colour layer is computed from the tile: red = labelled flood damage,
 * yellow = vegetation drop of more than 0.12 NDVI, green = healthy crop (post-event NDVI above 0.4).
 * Shares are of the labelled cropland in the tile.
 */
export const LEGEND = [
  { label: "Healthy crop", share: 47, swatch: "bg-[#2eaa50]" },
  { label: "Stressed", share: 18, swatch: "bg-[#f6c428]" },
  { label: "Damaged", share: 25, swatch: "bg-[#e2342c]" },
] as const;

const HIGHLIGHTS: { title: string; body: string; icon: ReactNode }[] = [
  {
    title: "Crop damage detection",
    body: "Optical change, burn index, radar flood water and trained models, per 10 m pixel.",
    icon: (
      <>
        <path d="M10 17V9" />
        <path d="M10 9c0-3 2-5.5 5.5-5.5C15.5 7 13 9 10 9Z" />
        <path d="M10 12c0-2.5-1.8-4.5-5-4.5 0 3 2 4.5 5 4.5Z" />
      </>
    ),
  },
  {
    title: "Affected land estimation",
    body: "Damaged hectares for each field, with an uncertainty range and the cloud-free share.",
    icon: (
      <>
        <path d="M3.5 6 10 3l6.5 3v8L10 17l-6.5-3z" />
        <path d="M10 3v14M3.5 6 10 9l6.5-3" />
      </>
    ),
  },
  {
    title: "Transparent claim verification",
    body: "The claim is checked against the satellite, with a risk score and a signed PDF of the evidence.",
    icon: (
      <>
        <path d="M10 2.75 16 5v4.5c0 3.75-2.6 6.6-6 8-3.4-1.4-6-4.25-6-8V5z" />
        <path d="m7.5 10 1.75 1.75L12.75 8" />
      </>
    ),
  },
];

export function SatelliteHero() {
  return (
    <section className="relative flex min-h-[360px] flex-col overflow-hidden bg-sage-950 p-6 text-white sm:p-10 lg:min-h-screen lg:p-12">
      <div aria-hidden className="absolute inset-0">
        <img src={base} alt="" className="h-full w-full object-cover" />
        <img src={classes} alt="" className="damage-reveal absolute inset-0 h-full w-full object-cover opacity-60 [--reveal-to:0.6]" />
        <div className="absolute inset-0 bg-[linear-gradient(180deg,rgb(10_34_22/0.55)_0%,rgb(10_34_22/0.05)_28%,rgb(10_34_22/0.2)_55%,rgb(10_34_22/0.94)_100%)]" />
        <div className="scan-line pointer-events-none absolute inset-x-0 h-[3px] bg-wheat-100 shadow-[0_0_24px_6px_rgb(245_235_207/0.55)]" />
      </div>

      <div className="relative flex items-start justify-between gap-4">
        <Brand tone="light" />
        <figure className="damage-reveal hidden rounded-xl bg-sage-950/70 px-3.5 py-3 text-xs ring-1 ring-white/15 backdrop-blur-sm sm:block">
          <ul className="space-y-1.5" aria-label="Map colours">
            {LEGEND.map((l) => (
              <li key={l.label} className="flex items-center gap-2">
                <span aria-hidden className={`h-2.5 w-2.5 rounded-sm ${l.swatch}`} />
                <span className="flex-1 text-white/90">{l.label}</span>
                <span className="num pl-4 font-semibold">{l.share}%</span>
              </li>
            ))}
          </ul>
          <figcaption className="mt-2 max-w-[13rem] border-t border-white/15 pt-2 leading-snug text-white/65">
            Sentinel-2 after a flood, South Asia, 2022. Shares of the cropland in view.
          </figcaption>
        </figure>
      </div>

      <div className="relative mt-auto max-w-2xl space-y-5 pt-16">
        <h1 className="text-[2rem] font-semibold leading-[1.06] tracking-tight sm:text-[2.6rem] lg:text-[3.1rem]">
          See what the satellite saw before you settle a crop claim.
        </h1>
        <p className="max-w-xl text-[0.975rem] leading-relaxed text-white/85">
          AgriShield AI compares Sentinel-2 and Sentinel-1 images from before and after a flood, fire or storm,
          measures how much of each field was damaged, and checks that against what the farmer claimed. It flags
          mismatches for a person to decide; it never approves or rejects a claim itself.
        </p>
        <ul className="hidden gap-6 border-t border-white/20 pt-5 sm:grid sm:grid-cols-3">
          {HIGHLIGHTS.map((h) => (
            <li key={h.title}>
              <svg width="22" height="22" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden className="text-wheat-300">
                {h.icon}
              </svg>
              <p className="mt-2 text-sm font-semibold">{h.title}</p>
              <p className="mt-1 text-[0.8125rem] leading-snug text-white/70">{h.body}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
