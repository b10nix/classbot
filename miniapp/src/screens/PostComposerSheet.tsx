import React, { useState } from 'react';
import { ImagePlus, X } from 'lucide-react';
import { ComposerSheet } from '../components/Primitives';

type ComposeMode = 'post' | 'confess_custom' | 'confess_anon';

export function PostComposerSheet({
  open,
  onClose,
  onSubmit,
  onToast,
}: {
  open: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    type: ComposeMode;
    body: string;
    signature?: string;
    mediaPreview?: string | null;
  }) => void;
  onToast: (msg: string, verified?: boolean) => void;
}) {
  const [mode, setMode] = useState<ComposeMode>('confess_anon');
  const [body, setBody] = useState('');
  const [signature, setSignature] = useState('');
  const [mediaPreview, setMediaPreview] = useState<string | null>(null);

  const handleFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
      onToast('Only JPG, PNG, or WEBP images allowed');
      return;
    }
    if (file.size > 2 * 1024 * 1024) {
      onToast('Image must be 2 MB or smaller');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => setMediaPreview(String(reader.result || ''));
    reader.readAsDataURL(file);
  };

  const handlePublish = (e: React.FormEvent) => {
    e.preventDefault();
    const clean = body.trim();
    if (!clean) return;
    if (mode === 'confess_custom' && !signature.trim()) {
      onToast('Enter a signature name for Named Confession');
      return;
    }
    onSubmit({
      type: mode,
      body: clean,
      signature: mode === 'confess_custom' ? signature.trim() : undefined,
      mediaPreview,
    });
    setBody('');
    setSignature('');
    setMediaPreview(null);
    onClose();
  };

  return (
    <ComposerSheet open={open} onClose={onClose} title="New Post">
      <form onSubmit={handlePublish} className="space-y-4">
        {/* 3-Mode Selector (/post, /confess, /confess1) */}
        <div className="grid grid-cols-3 p-1 rounded-2xl bg-[#F5F5F7] text-[13px]">
          {[
            { id: 'post' as ComposeMode, label: 'Post' },
            { id: 'confess_custom' as ComposeMode, label: 'Named' },
            { id: 'confess_anon' as ComposeMode, label: 'Anonymous' },
          ].map((opt) => (
            <button
              key={opt.id}
              type="button"
              onClick={() => setMode(opt.id)}
              className={`min-h-[34px] rounded-xl font-medium transition-all ${
                mode === opt.id
                  ? 'bg-white text-[#111111] shadow-[0_1px_4px_rgba(0,0,0,0.08)]'
                  : 'text-[#86868B]'
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>

        {mode === 'confess_custom' && (
          <input
            type="text"
            value={signature}
            onChange={(e) => setSignature(e.target.value)}
            maxLength={32}
            placeholder="Signature name (e.g. Night Owl)"
            className="w-full h-[44px] px-4 rounded-[16px] bg-[#F5F5F7] text-[14.5px] text-[#111111] placeholder:text-[#86868B] focus:outline-none"
          />
        )}

        <textarea
          rows={4}
          value={body}
          onChange={(e) => setBody(e.target.value)}
          placeholder={
            mode === 'post'
              ? 'Share something with campus (/post)...'
              : mode === 'confess_custom'
              ? 'Write a named confession (/confess)...'
              : 'Write an anonymous confession (/confess1)...'
          }
          className="w-full p-4 rounded-[20px] bg-[#F5F5F7] text-[15px] mm-body text-[#111111] placeholder:text-[#86868B] focus:outline-none resize-none"
          required
        />

        {mediaPreview && (
          <div className="relative rounded-[16px] overflow-hidden bg-[#F5F5F7]">
            <img src={mediaPreview} alt="Attachment preview" className="w-full max-h-[160px] object-cover" />
            <button
              type="button"
              onClick={() => setMediaPreview(null)}
              aria-label="Remove photo"
              className="absolute top-2 right-2 w-7 h-7 rounded-full bg-black/65 text-white flex items-center justify-center"
            >
              <X size={14} />
            </button>
          </div>
        )}

        <div className="flex items-center justify-between gap-2 text-[12.5px] text-[#86868B]">
          <label className="inline-flex items-center gap-1.5 text-[#111111] font-medium cursor-pointer">
            <ImagePlus size={16} strokeWidth={1.85} />
            <span>Attach photo</span>
            <input type="file" accept="image/jpeg,image/png,image/webp" onChange={handleFile} className="hidden" />
          </label>
          <span>
            {mode === 'post' ? 'Publishes via bot rules' : 'Reviewed by approvers'}
          </span>
        </div>

        <button
          type="submit"
          className="w-full min-h-[48px] rounded-full bg-[#111111] text-white text-[15px] font-semibold active:scale-[0.98] transition-transform"
        >
          {mode === 'post' ? 'Publish Post' : 'Submit Confession'}
        </button>
      </form>
    </ComposerSheet>
  );
}
