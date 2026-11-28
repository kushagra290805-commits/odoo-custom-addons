import React from 'react';
import { createRoot } from 'react-dom/client';
import copy from 'virtual:review-copy';
const page=document.documentElement.dataset.page;
createRoot(document.getElementById('root')).render(React.createElement('main',null,
  React.createElement('h1',null,copy[page]),
  React.createElement('a',{href:page==='home'?'./details/':'../'},page==='home'?'Details':'Home')));
