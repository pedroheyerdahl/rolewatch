import { FeedbackCheck } from 'rolewatch-web';

export function Standalone() {
  return <FeedbackCheck />;
}

export function InJobNotice() {
  return (
    <div style={{ maxWidth: 560 }}>
      <div className="notice job-action-feedback" role="status">
        <FeedbackCheck />
        <span className="job-feedback-text">Marked Senior Product Designer at Northwind Health as Submitted.</span>
        <button className="quiet">Undo</button>
        <button className="icon-button" aria-label="Dismiss message">×</button>
      </div>
    </div>
  );
}
