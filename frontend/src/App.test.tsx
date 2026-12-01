import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import App from './App';

describe('GrabFlow main flow',()=>{
 it('shows validation for an empty link',async()=>{render(<App/>);fireEvent.click(screen.getByRole('button',{name:/analyze/i}));expect(await screen.findByRole('alert')).toHaveTextContent('Add a video link');});
 it('uses the native mobile URL input instead of a clipboard button',()=>{render(<App/>);const input=screen.getByRole('textbox',{name:'Video URL'}) as HTMLInputElement;expect(input.type).toBe('url');expect(input.inputMode).toBe('url');expect(input.getAttribute('autocapitalize')).toBe('none');expect(screen.queryByRole('button',{name:/paste/i})).not.toBeInTheDocument();});
 it('analyzes a link and shows quality cards',async()=>{const mock=vi.fn().mockResolvedValue({ok:true,json:async()=>({title:'Sample clip',thumbnail:null,duration:61,uploader:'Test channel',isPlaylist:false,qualities:[{height:1080,label:'1080p',fps:60,codec:'avc1',container:'MP4',size:5000,sizeLabel:'5 KB',hdr:false}],audioOptions:[{id:'a',label:'Original audio',format:'M4A',codec:'aac',bitrate:128,size:null,sizeLabel:null}]})});vi.stubGlobal('fetch',mock);render(<App/>);fireEvent.change(screen.getByRole('textbox',{name:'Video URL'}),{target:{value:'https://example.com/watch'}});fireEvent.click(screen.getByRole('button',{name:/analyze/i}));expect(await screen.findByText('Sample clip')).toBeInTheDocument();expect(screen.getByText('1080p')).toBeInTheDocument();});
});
