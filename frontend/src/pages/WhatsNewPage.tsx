import { useEffect } from "react";
import { Link } from "react-router";
import { markNewsSeen } from "@/lib/newsSeen";
import { NEWS } from "@/whatsNew";

const dateFormat = new Intl.DateTimeFormat("en-GB", { dateStyle: "long", timeZone: "UTC" });

const WhatsNewPage = () => {
  useEffect(() => {
    markNewsSeen();
    // The router keeps the last page's scroll position
    window.scrollTo(0, 0);
  }, []);

  return (
    <div className="container max-w-4xl mx-auto py-8 px-6">
      <h1 className="text-4xl font-bold mb-10">What's new</h1>
      {NEWS.map(({ date, title, text, link, film }) => (
        <article key={date} className="mb-10">
          <h2 className="text-2xl font-semibold">{title}</h2>
          <time dateTime={date} className="text-sm text-muted-foreground">
            {dateFormat.format(new Date(date))}
          </time>
          <p className="mt-3 max-w-2xl text-muted-foreground">{text}</p>
          {link && (
            <Link to={link.to} className="mt-3 inline-block text-primary hover:underline">
              {link.label}
            </Link>
          )}
          {film && (
            <video
              ref={playUnlessMotionIsReduced}
              src={film.src}
              poster={film.still}
              aria-label={film.alt}
              width={film.width}
              height={film.height}
              muted
              loop
              playsInline
              controls
              preload="none"
              className="mt-4 h-auto w-full rounded-lg border border-border"
            />
          )}
        </article>
      ))}
    </div>
  );
};

function playUnlessMotionIsReduced(video: HTMLVideoElement | null): void {
  if (!video || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  // A browser that refuses to start it leaves the still, with the controls to play it
  video.play().catch(() => {});
}

export default WhatsNewPage;
