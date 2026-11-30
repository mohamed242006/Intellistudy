import Link from "next/link";
import { Icon } from "../icons/Icon";

type Crumb = { label: string; href?: string };

/** The page one level up: the last linked crumb (the trail is ordered from the root to the current page). */
export function parentOf(items: ReadonlyArray<Crumb>): (Crumb & { href: string }) | null {
  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i]!;
    if (item.href) return { label: item.label, href: item.href };
  }
  return null;
}

/**
 * "Back to <parent>": always the page's logical parent, never browser history, so it works the same after a reload,
 * from a bookmark or in a new tab. 44 px tall touch target; the label names where it goes (rendered as text, F-M4-03).
 */
export function BackLink({ href, label }: { href: string; label: string }) {
  return (
    <Link
      href={href}
      data-testid="back-link"
      className="-ml-2 inline-flex min-h-11 items-center gap-1 self-start rounded-md px-2 text-label wrap-anywhere text-fg-secondary hover:bg-subtle hover:text-fg"
    >
      <Icon name="chevronRight" size={16} className="shrink-0 rotate-180" />
      <span className="min-w-0">Back to {label}</span>
    </Link>
  );
}

/**
 * Breadcrumb (UI §6.4): `text/caption` secondary, two spaces around "/" as drawn. Parents are links (UI §18 D-5); the
 * current page is plain text with `aria-current="page"`. Labels are rendered as text (F-M4-03).
 * Above it, a back link to the parent crumb (`back={false}` to leave it out).
 */
export function Breadcrumb({ items, back = true }: { items: ReadonlyArray<Crumb>; back?: boolean }) {
  const parent = back ? parentOf(items) : null;
  return (
    <div className="flex min-w-0 flex-col gap-1">
      {parent ? <BackLink href={parent.href} label={parent.label} /> : null}
      <nav aria-label="Breadcrumb">
        <ol className="flex flex-wrap items-center text-caption text-fg-secondary">
          {items.map((item, index) => (
            <li key={`${index}-${item.label}`} className="flex min-w-0 items-center">
              {index > 0 ? (
                <span aria-hidden="true" className="whitespace-pre">
                  {"  /  "}
                </span>
              ) : null}
              {item.href ? (
                <Link href={item.href} className="rounded-sm wrap-anywhere hover:text-fg hover:underline">
                  {item.label}
                </Link>
              ) : (
                <span aria-current="page" className="wrap-anywhere">
                  {item.label}
                </span>
              )}
            </li>
          ))}
        </ol>
      </nav>
    </div>
  );
}
